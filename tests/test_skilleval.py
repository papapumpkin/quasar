"""Tests for scripts/skilleval.py. Run: python3 -m unittest -v tests.test_skilleval

Every model call goes to tests/fake_claude.py (through fake_claude.executable()); no
test calls the real claude.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_claude  # noqa: E402
from quasar_core.skilleval import atomizer  # noqa: E402
from quasar_core.skilleval import cli  # noqa: E402
from quasar_core.skilleval import common  # noqa: E402
from quasar_core.skilleval import comparing  # noqa: E402
from quasar_core.skilleval import modelcall  # noqa: E402
from quasar_core.skilleval import mutation_tests  # noqa: E402
from quasar_core.skilleval import paired_tasks  # noqa: E402
from quasar_core.skilleval import probe_results  # noqa: E402
from quasar_core.skilleval import probing  # noqa: E402
from quasar_core.skilleval import reporting  # noqa: E402
from quasar_core.skilleval import results_kinds  # noqa: E402
from quasar_core.skilleval import scenario_gen  # noqa: E402
from quasar_core.skilleval import transcript_grading  # noqa: E402

FAKE = ROOT / "tests" / "fake_claude.py"
SAMPLE = ROOT / "tests" / "fixtures" / "skilleval" / "sample-skill.md"
ENV_KEYS = ("QUASAR_SKILLEVAL_CLAUDE", "QUASAR_SKILLEVAL_CACHE", "QUASAR_SKILLEVAL_TIMEOUT",
            "FAKE_CLAUDE_LOG", "FAKE_CLAUDE_MODE", "CLAUDE_CODE_DISABLE_AUTO_MEMORY", "PATH", "HOME")


def run_main(*argv) -> tuple[int, str, str]:
    """Run skilleval's main in-process; (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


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
        os.environ["QUASAR_SKILLEVAL_CLAUDE"] = fake_claude.executable()
        os.environ["QUASAR_SKILLEVAL_CACHE"] = str(self.cache)
        os.environ["FAKE_CLAUDE_LOG"] = str(self.log)
        os.environ.pop("FAKE_CLAUDE_MODE", None)
        os.environ.pop("QUASAR_SKILLEVAL_TIMEOUT", None)
        os.environ.pop("CLAUDE_CODE_DISABLE_AUTO_MEMORY", None)

    def chdir(self, path) -> None:
        """Make path the working directory for the rest of the test."""
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(path)

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    run_main = staticmethod(run_main)


class CallModelTests(FakeClaudeCase):

    def test_plain_call_returns_text_and_cost(self):
        r = modelcall.call_model("haiku", "sys", "hello")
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
        r = modelcall.call_model("sonnet", "sys", "Question: a b\nExpected answer: b\n",
                                 atomizer.LEAK_SCHEMA)
        self.assertEqual(r["data"]["leaks"], True)
        argv = self.calls()[0]["argv"]
        self.assertEqual(json.loads(argv[argv.index("--json-schema") + 1]), atomizer.LEAK_SCHEMA)

    def test_cache_returns_stored_result_for_free(self):
        first = modelcall.call_model("haiku", "s", "p", cache_dir=self.cache)
        second = modelcall.call_model("haiku", "s", "p", cache_dir=self.cache)
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(second["cost_usd"], 0.0)
        self.assertEqual(second["text"], first["text"])
        self.assertEqual(len(self.calls()), 1)

    def test_cache_key_covers_every_input(self):
        modelcall.call_model("haiku", "s", "p", cache_dir=self.cache)
        variants = [
            dict(model="sonnet", system="s", prompt="p"),
            dict(model="haiku", system="s2", prompt="p"),
            dict(model="haiku", system="s", prompt="p2"),
            dict(model="haiku", system="s", prompt="p", schema=atomizer.LEAK_SCHEMA),
            dict(model="haiku", system="s", prompt="p", sample=1),
        ]
        for v in variants:
            with self.subTest(**{k: str(x)[:20] for k, x in v.items()}):
                r = modelcall.call_model(cache_dir=self.cache, **v)
                self.assertFalse(r["cached"])
        self.assertEqual(len(self.calls()), 1 + len(variants))

    def test_cleanups_failed_validation_carries_the_calls_cost(self):
        def reject(data):
            raise modelcall.ModelError("bad reply")

        with self.assertRaisesRegex(modelcall.ModelError, "bad reply") as caught:
            modelcall.call_model("haiku", "s", "p", cache_dir=self.cache, validate=reject)
        self.assertEqual(caught.exception.cost_usd, 0.0125)
        self.assertEqual(modelcall.ModelError("no call").cost_usd, 0.0)
        self.assertFalse(self.cache.exists())

    def test_no_cache_dir_always_calls(self):
        modelcall.call_model("haiku", "s", "p")
        modelcall.call_model("haiku", "s", "p")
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
                with self.assertRaisesRegex(modelcall.ModelError, message):
                    modelcall.call_model("haiku", "s", "p", {"type": "object", "properties": {}},
                                         cache_dir=self.cache)
        self.assertFalse(self.cache.exists(), "a failed call must not be cached")

    def test_missing_executable_raises_model_error(self):
        os.environ["QUASAR_SKILLEVAL_CLAUDE"] = str(self.tmp / "no-such-claude")
        with self.assertRaisesRegex(modelcall.ModelError, "not found"):
            modelcall.call_model("haiku", "s", "p")

    def test_timeout_raises_model_error(self):
        os.environ["FAKE_CLAUDE_MODE"] = "sleep"
        os.environ["QUASAR_SKILLEVAL_TIMEOUT"] = "0.5"
        with self.assertRaisesRegex(modelcall.ModelError, "longer than 0.5s"):
            modelcall.call_model("haiku", "s", "p")


class CallModelRetryTests(FakeClaudeCase):
    """call_model_retry with a scripted run_claude: each item is a reply's data or an error to raise."""

    def retry(self, script: list, **kwargs) -> tuple[mock.Mock, dict]:
        def reject_bad(data):
            if data != {"ok": True}:
                raise modelcall.ModelError("bad reply")

        effects = [e if isinstance(e, Exception) else {"text": "", "data": e, "cost_usd": 0.5} for e in script]
        with mock.patch.object(modelcall, "run_claude", side_effect=effects) as run:
            return run, modelcall.call_model_retry("m", "sys", "p", {"type": "object"}, cache_dir=self.cache,
                                                   validate=reject_bad, **kwargs)

    def test_retry_returns_the_first_accepted_reply_with_every_request_costed(self):
        run, reply = self.retry([{"ok": False}, {"ok": False}, {"ok": True}])
        self.assertEqual(reply, {"text": "", "data": {"ok": True}, "cost_usd": 1.5, "cached": False})
        self.assertEqual(run.call_args_list, [mock.call("m", "sys", "p", {"type": "object"})] * 3)
        run, again = self.retry([])
        self.assertEqual(again, {"text": "", "data": {"ok": True}, "cost_usd": 0.0, "cached": True})

    def test_retry_makes_one_call_when_the_first_reply_is_accepted(self):
        run, reply = self.retry([{"ok": True}])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(reply, {"text": "", "data": {"ok": True}, "cost_usd": 0.5, "cached": False})
        self.assertEqual(modelcall.call_model("m", "sys", "p", {"type": "object"}, cache_dir=self.cache),
                         {**reply, "cost_usd": 0.0, "cached": True})

    def test_retry_gives_up_after_attempts_requests_with_the_summed_cost(self):
        for kwargs, requests in (({}, 5), ({"attempts": 2}, 2)):
            with self.subTest(requests=requests), self.assertRaises(modelcall.ModelError) as cm:
                self.retry([{"ok": False}] * 9, **kwargs)
            self.assertEqual(str(cm.exception), f"bad reply ({requests} request(s) made, every reply rejected)")
            self.assertEqual(cm.exception.cost_usd, 0.5 * requests)
        self.assertEqual(list(self.cache.rglob("*.json")), [])

    def test_a_run_claude_error_ends_the_retry_and_keeps_the_rejected_replies_cost(self):
        with self.assertRaises(modelcall.ModelError) as cm:
            self.retry([{"ok": False}, modelcall.ModelError("'claude' exited 3: boom"), {"ok": True}])
        self.assertEqual(str(cm.exception), "'claude' exited 3: boom")
        self.assertEqual(cm.exception.cost_usd, 0.5)


class IsolationTests(FakeClaudeCase):
    """Every call runs in an empty temporary directory with auto-memory off."""

    def test_atomize_and_probe_calls_are_isolated_from_the_repository(self):
        in_git = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=ROOT,
                                capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(in_git.stdout.strip(), "true", "the tests run from a git work tree")
        self.chdir(ROOT)
        atoms = self.tmp / "atoms"
        code, _, stderr = self.run_main("atomize", str(SAMPLE), "--out", str(atoms), "--count", "6")
        self.assertEqual(code, 0, stderr)
        code, _, stderr = self.run_main("probe", str(SAMPLE), "--atoms", str(atoms / "atoms.json"),
                                        "--out", str(self.tmp / "results.json"))
        self.assertEqual(code, 0, stderr)
        calls = self.calls()
        kinds = {"answer" if "--json-schema" not in c["argv"] else
                 next(iter(json.loads(c["argv"][c["argv"].index("--json-schema") + 1])["properties"]))
                 for c in calls}
        self.assertEqual(kinds, {"atoms", "leaks", "answer", "lenient"})
        for c in calls:
            self.assertEqual({k: c[k] for k in ("cwd_in_git", "cwd_is_temp", "auto_memory_disabled")},
                             {"cwd_in_git": False, "cwd_is_temp": True, "auto_memory_disabled": True})

    def test_cache_entry_from_before_isolation_is_not_reused(self):
        model, system, prompt, schema, sample = "haiku", "s", "p", None, 0
        old_key = hashlib.sha256(json.dumps({"model": model, "system": system, "prompt": prompt,
                                             "schema": schema, "sample": sample},
                                            sort_keys=True).encode()).hexdigest()
        self.assertNotEqual(old_key, modelcall.cache_key(model, system, prompt, schema, sample))
        stale = self.cache / old_key[:2] / f"{old_key}.json"
        stale.parent.mkdir(parents=True)
        stale.write_text(json.dumps({"text": "Per your memory notes, ...", "data": None, "cost_usd": 0.5}))
        r = modelcall.call_model(model, system, prompt, schema, cache_dir=self.cache, sample=sample)
        self.assertEqual(r, {"text": "[without skill] p", "data": None, "cost_usd": 0.0125,
                             "cached": False})
        self.assertEqual(len(self.calls()), 1)

    def test_relative_executable_path_is_resolved_before_the_cwd_changes(self):
        self.chdir(ROOT)
        os.environ["QUASAR_SKILLEVAL_CLAUDE"] = "tests/fake_claude.py"
        r = modelcall.call_model("haiku", "s", "p")
        self.assertEqual(r["text"], "[without skill] p")
        self.assertEqual(len(self.calls()), 1)

    def test_bare_executable_name_is_looked_up_on_path(self):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "fake-claude").symlink_to(FAKE)
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        os.environ["QUASAR_SKILLEVAL_CLAUDE"] = "fake-claude"
        self.assertEqual(modelcall.call_model("haiku", "s", "p")["text"], "[without skill] p")
        os.environ["QUASAR_SKILLEVAL_CLAUDE"] = "no-such-claude-anywhere"
        with self.assertRaisesRegex(modelcall.ModelError, "'no-such-claude-anywhere': not found"):
            modelcall.call_model("haiku", "s", "p")

    def test_call_directories_are_removed_on_success_and_failure(self):
        temp_root = self.tmp / "temp-root"
        temp_root.mkdir()
        saved = tempfile.tempdir
        self.addCleanup(setattr, tempfile, "tempdir", saved)
        tempfile.tempdir = str(temp_root)
        made = []
        real_mkdtemp = tempfile.mkdtemp

        def recording_mkdtemp(*args, **kwargs):
            path = real_mkdtemp(*args, **kwargs)
            made.append(path)
            return path
        self.addCleanup(setattr, tempfile, "mkdtemp", real_mkdtemp)
        tempfile.mkdtemp = recording_mkdtemp
        os.environ["QUASAR_SKILLEVAL_TIMEOUT"] = "0.5"
        for mode, message in (("", None), ("exit", "exited 3"), ("garbage", "isn't JSON"),
                              ("sleep", "longer than 0.5s")):
            with self.subTest(mode=mode or "success"):
                made.clear()
                os.environ["FAKE_CLAUDE_MODE"] = mode
                if message is None:
                    modelcall.call_model("haiku", "s", "p")
                else:
                    with self.assertRaisesRegex(modelcall.ModelError, message):
                        modelcall.call_model("haiku", "s", "p")
                self.assertEqual(len(made), 1)
                self.assertEqual(Path(made[0]).parent, temp_root)
                self.assertTrue(Path(made[0]).name.startswith("skilleval-call-"))
                self.assertEqual(list(temp_root.iterdir()), [])


class OutcomeTests(unittest.TestCase):

    def test_outcome_table(self):
        self.assertEqual(probe_results.outcome(True, True), "redundant")
        self.assertEqual(probe_results.outcome(True, False), "harmful")
        self.assertEqual(probe_results.outcome(False, True), "novel")
        self.assertEqual(probe_results.outcome(False, False), "ineffective")
        self.assertEqual(probe_results.OUTCOMES, ("redundant", "harmful", "novel", "ineffective"))

    def test_arm_passes_by_strict_majority(self):
        cases = [
            ([], False), ([True], True), ([False], False),
            ([True, False], False), ([True, True], True),
            ([True, False, False], False), ([True, True, False], True), ([True, True, True], True),
        ]
        for verdicts, expected in cases:
            with self.subTest(verdicts=verdicts):
                self.assertIs(probe_results.arm_passes(verdicts), expected)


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
        self.assertEqual(atomizer.load_atoms(self.write(good_atoms_doc())), good_atoms_doc())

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

        cases = [(f"missing {k}", without(k), k) for k in atomizer.ATOMS_KEYS]
        cases += [
            ("version 2", lambda d: d.update(version=2), "version"),
            ("atoms not a list", lambda d: d.update(atoms={}), "not a list"),
        ]
        cases += [(f"atom missing {f}", atom(**{f: None}), f"missing {f}") for f in atomizer.ATOM_FIELDS]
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
                    atomizer.load_atoms(self.write(doc))

    def test_rejects_invalid_json(self):
        with self.assertRaisesRegex(ValueError, "not valid JSON"):
            atomizer.load_atoms(self.write("{nope"))


class AtomizeTests(FakeClaudeCase):

    def atomize(self, out, *extra):
        return self.run_main("atomize", str(SAMPLE), "--out", str(out), "--count", "6", *extra)

    def test_writes_atoms_without_leaks_or_malformed_atoms(self):
        out = self.tmp / "out"
        code, stdout, stderr = self.atomize(out)
        self.assertEqual(code, 0, stderr)
        doc = atomizer.load_atoms(out / "atoms.json")
        self.assertEqual(list(doc), [*atomizer.ATOMS_KEYS, "skill_text"])
        self.assertEqual(doc["skill_text"], SAMPLE.read_text())
        self.assertEqual(doc["skill"], common.stored_path(SAMPLE))
        self.assertEqual(doc["skill_sha256"], common.sha256_file(SAMPLE))
        self.assertEqual((doc["model"], doc["draw"]), ("us.anthropic.claude-sonnet-5-5", 0))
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

    def test_audit_learning_invalid_atomizer_and_leak_replies_are_not_cached(self):
        for mode, message, schema in (("no_atoms", "has no 'atoms' list", "atoms"),
                                      ("bad_leak", "leak check's reply has no bool 'leaks'", "leaks")):
            with self.subTest(mode=mode):
                cache = self.tmp / f"cache-{mode}"
                os.environ["FAKE_CLAUDE_MODE"] = mode
                code, _, stderr = self.atomize(self.tmp / mode, "--cache", str(cache))
                self.assertEqual(code, 1)
                self.assertIn(message, stderr)
                os.environ.pop("FAKE_CLAUDE_MODE")
                self.log.unlink()
                code, stdout, stderr = self.atomize(self.tmp / mode, "--cache", str(cache))
                self.assertEqual(code, 0, stderr)
                asked = [c for c in self.calls() if f'"{schema}"' in c["argv"][c["argv"].index("--json-schema") + 1]]
                self.assertTrue(asked, f"the {schema} reply was replayed from the cache")
                self.assertEqual(stdout.strip(), "atoms: 5 kept, 1 leaks dropped, 2 invalid dropped, "
                                 f"cost ${len(self.calls()) * 0.0125:.4f}")

    def test_atomizer_prompt_numbers_lines_and_asks_for_count(self):
        self.atomize(self.tmp / "out")
        first = self.calls()[0]
        self.assertIn("about 6 atoms", first["stdin"])
        self.assertIn("   1 | ---", first["stdin"])
        self.assertIn("us.anthropic.claude-sonnet-5-5", first["argv"])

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
                "method", "context_sha256", "scenarios_file", "scenarios_sha256",
                "answerer", "judge", "samples", "cost_usd", "atoms"]


class ProbeTests(FakeClaudeCase):

    def setUp(self):
        super().setUp()
        code, _, stderr = self.run_main("atomize", str(SAMPLE), "--out", str(self.tmp / "atoms"),
                                        "--count", "6")
        self.assertEqual(code, 0, stderr)
        self.atoms_file = self.tmp / "atoms" / "atoms.json"
        self.atoms = atomizer.load_atoms(self.atoms_file)["atoms"]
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
        self.assertIsNone(probe_results.results_problem(doc))
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["skill"], common.stored_path(SAMPLE))
        self.assertEqual(doc["skill_sha256"], common.sha256_file(SAMPLE))
        self.assertEqual(doc["skill_words"], len(SAMPLE.read_text().split()))
        self.assertEqual(doc["atoms_file"], common.stored_path(self.atoms_file))
        self.assertEqual((doc["method"], doc["context_sha256"], doc["scenarios_file"],
                          doc["scenarios_sha256"]), ("question", None, None, None))
        self.assertEqual(doc["atoms_sha256"], common.sha256_file(self.atoms_file))
        self.assertEqual((doc["answerer"], doc["judge"], doc["samples"]), ("us.anthropic.claude-haiku-5-5", "us.anthropic.claude-sonnet-5-5", 3))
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
                    expected = probe_results.outcome(probe_results.arm_passes(entry["without"][mode]),
                                                     probe_results.arm_passes(entry["with"][mode]))
                    self.assertEqual(entry["outcome"][mode], expected)
                strict_outcomes.add(entry["outcome"]["strict"])
        self.assertGreaterEqual(len(strict_outcomes), 2)
        counts = {o: sum(e["outcome"]["strict"] == o for e in doc["atoms"]) for o in probe_results.OUTCOMES}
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
            self.assertEqual(argv[argv.index("--model") + 1], "us.anthropic.claude-haiku-5-5")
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
            self.assertEqual(argv[argv.index("--model") + 1], "us.anthropic.claude-sonnet-5-5")
            self.assertEqual(json.loads(argv[argv.index("--json-schema") + 1]), probing.JUDGE_SCHEMA)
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
        self.assertEqual(doc["skill"], common.stored_path(edited))
        self.assertEqual(doc["skill_sha256"], common.sha256_file(edited))
        self.assertNotEqual(doc["skill_sha256"], common.sha256_file(SAMPLE))
        self.assertEqual(doc["skill_words"], len(SAMPLE.read_text().split()) + 4)
        systems = [c["argv"][c["argv"].index("--system-prompt") + 1] for c in self.calls()
                   if "--json-schema" not in c["argv"]]
        with_systems = {s for s in systems if "<skill>" in s}
        self.assertEqual(len(with_systems), 1)
        self.assertIn(edited.read_text(), with_systems.pop())

    def test_judge_verdict_rejects_missing_and_mistyped_fields(self):
        good = {"lenient": True, "strict": False, "reason": "r"}
        self.assertEqual(probing.judge_verdict(good), good)
        for field, bad in (("lenient", None), ("strict", None), ("reason", None),
                           ("lenient", "yes"), ("strict", 1), ("reason", 3)):
            with self.subTest(field=field, bad=bad):
                data = dict(good)
                if bad is None:
                    del data[field]
                else:
                    data[field] = bad
                with self.assertRaisesRegex(modelcall.ModelError, f"no (bool|str) '{field}'"):
                    probing.judge_verdict(data)

    def test_audit_learning_an_invalid_judge_reply_is_not_cached(self):
        os.environ["FAKE_CLAUDE_MODE"] = "bad_judge"
        code, _, stderr = self.probe()
        self.assertEqual(code, 1)
        self.assertIn("judge's reply has no bool 'lenient'", stderr)
        os.environ.pop("FAKE_CLAUDE_MODE")
        self.log.unlink()
        code, _, stderr = self.probe()
        self.assertEqual(code, 0, stderr)
        judged = [c for c in self.calls() if "--json-schema" in c["argv"]]
        self.assertEqual(len(judged), 2 * len(self.atoms))   # every judge call asked again
        self.assertIsNone(probe_results.results_problem(json.loads(self.results.read_text())))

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


FIXTURES = ROOT / "tests" / "fixtures" / "skilleval"
BASE = "tests/fixtures/skilleval/results-base.json"
REGRESSED = "tests/fixtures/skilleval/results-regressed.json"
ATOMS_SAMPLE = "tests/fixtures/skilleval/atoms-sample.json"
REPORT_HEADINGS = ["## Summary", "## Outcome counts", "## Significance", "## Harmful atoms",
                   "## Ineffective atoms", "## Per-line view"]
ARM_PASSES = {"redundant": (True, True), "harmful": (True, False),
              "novel": (False, True), "ineffective": (False, False)}


def arm(passes: bool, answer: str) -> dict:
    return {"answers": [answer], "lenient": [passes], "strict": [passes], "reasons": ["r"]}


class ReportCompareCase(unittest.TestCase):
    """Runs from the repository root, as the fixtures' relative paths need."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        cwd = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(os.chdir, cwd)

    run_main = staticmethod(run_main)

    def make_case(self, skill_text: str, specs: list, name: str = "case") -> tuple[Path, Path, Path]:
        """Write a skill, its atoms and one-sample results; specs are (id, [first, last], strict outcome).

        Every atom's lenient outcome equals its strict one. Returns (skill, atoms, results) paths.
        """
        d = self.tmp / name
        d.mkdir()
        skill = d / "SKILL.md"
        skill.write_text(skill_text)
        atoms = d / "atoms.json"
        atoms.write_text(json.dumps({
            "version": 1, "skill": str(skill), "skill_sha256": common.sha256_file(skill),
            "model": "sonnet", "draw": 0, "cost_usd": 0.0, "dropped_leaks": 0, "dropped_invalid": 0,
            "atoms": [{"id": i, "kind": "contract", "lines": lines, "question": f"question {i}?",
                       "answer": f"answer {i}"} for i, lines, _ in specs],
        }))
        results = d / "results.json"
        results.write_text(json.dumps(self.results_doc(skill, atoms, specs)))
        return skill, atoms, results

    @staticmethod
    def results_doc(skill: Path, atoms: Path, specs: list) -> dict:
        entries = []
        for i, _, o in specs:
            without, with_ = ARM_PASSES[o]
            entries.append({"id": i, "without": arm(without, f"plain answer {i}"),
                            "with": arm(with_, f"skilled answer {i}"),
                            "outcome": {"lenient": o, "strict": o}})
        return {"version": 1, "skill": str(skill), "skill_sha256": common.sha256_file(skill),
                "skill_words": len(skill.read_text().split()), "atoms_file": str(atoms),
                "atoms_sha256": common.sha256_file(atoms), "answerer": "haiku", "judge": "sonnet",
                "samples": 1, "cost_usd": 0.5, "atoms": entries}

    def section(self, text: str, heading: str) -> str:
        start = text.index(heading + "\n")
        rest = text[start + len(heading) + 1:]
        nxt = rest.find("\n## ")
        return rest if nxt < 0 else rest[:nxt]


class FixtureTests(ReportCompareCase):

    def test_fixture_hashes_match_the_files(self):
        atoms = json.loads((FIXTURES / "atoms-sample.json").read_text())
        self.assertEqual(atoms["skill_sha256"], common.sha256_file(FIXTURES / "sample-skill.md"))
        self.assertEqual(atoms["skill"], "tests/fixtures/skilleval/sample-skill.md")
        atomizer.load_atoms(FIXTURES / "atoms-sample.json")
        for name in ("results-base.json", "results-regressed.json"):
            with self.subTest(fixture=name):
                doc = results_kinds.load_results(FIXTURES / name)
                self.assertEqual(doc["skill_sha256"], common.sha256_file(FIXTURES / "sample-skill.md"))
                self.assertEqual(doc["atoms_sha256"], common.sha256_file(FIXTURES / "atoms-sample.json"))
                self.assertEqual(doc["atoms_file"], ATOMS_SAMPLE)
                for a in doc["atoms"]:
                    self.assertEqual(a["outcome"], probe_results.atom_outcomes(a), a["id"])

    def test_base_covers_every_strict_outcome_and_regressed_has_a_regression(self):
        base = results_kinds.load_results(FIXTURES / "results-base.json")
        self.assertEqual({probe_results.atom_outcomes(a)["strict"] for a in base["atoms"]},
                         set(probe_results.OUTCOMES))
        regressed = results_kinds.load_results(FIXTURES / "results-regressed.json")
        lost = [n["id"] for b, n in zip(base["atoms"], regressed["atoms"])
                if probe_results.arm_passes(b["with"]["strict"]) and not probe_results.arm_passes(n["with"]["strict"])]
        self.assertTrue(lost)


class ReportTests(ReportCompareCase):

    def test_headings_in_order_with_their_contents(self):
        code, out, err = self.run_main("report", BASE)
        self.assertEqual(code, 0, err)
        headings = [line for line in out.splitlines() if line.startswith("## ")]
        self.assertEqual(headings, REPORT_HEADINGS)
        summary = self.section(out, "## Summary")
        for text in ("tests/fixtures/skilleval/sample-skill.md", "haiku", "sonnet", "3", "$0.2874", "208"):
            self.assertIn(text, summary)
        self.assertNotIn("Skill atomized", summary)
        counts = self.section(out, "## Outcome counts")
        for row in ("| redundant | 5 | 3 |", "| harmful | 2 | 1 |", "| novel | 2 | 4 |",
                    "| ineffective | 1 | 2 |"):
            self.assertIn(row, counts)
        harmful = self.section(out, "## Harmful atoms")
        self.assertEqual(re.findall(r"^### (a\d+)", harmful, re.M), ["a06", "a10"])
        for text in ("contract, lines 20-21", "Which teas get milk?", "Black tea only; never green tea.",
                     "strict fail: Both, to taste.", "strict pass: Black tea, not green."):
            self.assertIn(text, harmful)
        ineffective = self.section(out, "## Ineffective atoms")
        self.assertEqual(re.findall(r"^### (a\d+)", ineffective, re.M), ["a07"])
        self.assertIn("https://example.com/kettle", ineffective)
        lines = self.section(out, "## Per-line view")
        self.assertIn(" 7 R Good tea depends", lines)
        self.assertIn(" 1 · ---", lines)

    def test_line_markers_follow_urgency(self):
        text = "".join(f"line {n}\n" for n in range(1, 11))
        specs = [("a1", [1, 6], "redundant"), ("a2", [2, 5], "novel"), ("a3", [3, 4], "ineffective"),
                 ("a4", [4, 4], "harmful"), ("a5", [6, 8], "novel"), ("a6", [8, 9], "redundant")]
        _, _, results = self.make_case(text, specs)
        code, out, err = self.run_main("report", str(results))
        self.assertEqual(code, 0, err)
        markers = re.findall(r"^\s*(\d+) (\S) line \d+$", self.section(out, "## Per-line view"), re.M)
        self.assertEqual("".join(m for _, m in markers), "RNIHNNNNR·")
        self.assertEqual(reporting.line_outcomes(
            [{"id": "x", "lines": [2, 3]}, {"id": "y", "lines": [3, 3]}],
            {"x": "harmful", "y": "redundant"}, 3), [None, "harmful", "harmful"])

    def test_outcomes_are_recomputed_from_verdicts(self):
        _, _, results = self.make_case("one\ntwo\n", [("a1", [1, 2], "harmful")])
        doc = json.loads(results.read_text())
        doc["atoms"][0]["outcome"] = {"lenient": "novel", "strict": "novel"}
        results.write_text(json.dumps(doc))
        code, out, _ = self.run_main("report", str(results))
        self.assertEqual(code, 0)
        self.assertIn("### a1", self.section(out, "## Harmful atoms"))
        self.assertIn("1 H one", out)

    def test_changed_skill_skips_only_the_per_line_view(self):
        changed = self.tmp / "changed.md"
        changed.write_text((FIXTURES / "sample-skill.md").read_text() + "- One more rule.\n")
        code, out, err = self.run_main("report", BASE, "--skill", str(changed))
        self.assertEqual(code, 0, err)
        self.assertEqual([line for line in out.splitlines() if line.startswith("## ")], REPORT_HEADINGS)
        self.assertIn("| novel | 2 | 4 |", out)
        self.assertIn("### a06", out)
        lines = self.section(out, "## Per-line view")
        self.assertIn("skipped", lines)
        self.assertIn("changed since atomizing", lines)
        self.assertNotIn("Good tea depends", lines)

    def test_summary_names_the_atomized_skill_when_different(self):
        skill, atoms, results = self.make_case("one\n", [("a1", [1, 1], "novel")])
        other = self.tmp / "edited.md"
        other.write_text("one, edited\n")
        doc = json.loads(results.read_text())
        doc["skill"] = str(other)
        results.write_text(json.dumps(doc))
        code, out, _ = self.run_main("report", str(results))
        self.assertEqual(code, 0)
        summary = self.section(out, "## Summary")
        self.assertIn(f"Skill probed: {other}", summary)
        self.assertIn(f"Skill atomized: {skill}", summary)

    def test_missing_or_stale_atoms_file_exits_2(self):
        _, atoms, results = self.make_case("one\n", [("a1", [1, 1], "novel")])
        atoms.write_text(atoms.read_text() + "\n")
        code, _, err = self.run_main("report", str(results))
        self.assertEqual(code, 2)
        self.assertIn(str(atoms), err)
        self.assertIn("changed", err)
        atoms.unlink()
        code, _, err = self.run_main("report", str(results))
        self.assertEqual(code, 2)
        self.assertIn(str(atoms), err)
        self.assertIn("missing", err)

    def test_html_is_self_contained_and_escaped(self):
        text = "# Title\nSee https://example.com/a?b=1&c=2 and <tag> here.\nplain\n"
        _, _, results = self.make_case(text, [("a1", [2, 2], "harmful"), ("a2", [1, 3], "novel")])
        out = self.tmp / "r.html"
        code, _, err = self.run_main("report", str(results), "--html", str(out))
        self.assertEqual(code, 0, err)
        page = out.read_text()
        self.assertNotIn("<script", page.lower())
        self.assertNotRegex(page, r"(src=|href=|url\()\s*[\"']?https?:")
        self.assertNotIn("<tag>", page)
        self.assertIn("See https://example.com/a?b=1&amp;c=2 and &lt;tag&gt; here.", page)
        self.assertRegex(page, r'class="l harmful"><span class="n">2</span>')
        self.assertRegex(page, r'class="l novel"><span class="n">1</span>')
        self.assertIn("legend", page)
        self.assertIn("<style>", page)
        for o in probe_results.OUTCOMES:
            self.assertIn(f"<td>{o}</td>", page)


class CompareTests(ReportCompareCase):

    def test_same_results_exit_0(self):
        code, out, err = self.run_main("compare", BASE, BASE)
        self.assertEqual(code, 0, err)
        self.assertIn("Words: 208 → 208", out)
        self.assertIn("PASS", out)

    def test_regression_exits_1_and_is_shown(self):
        code, out, _ = self.run_main("compare", BASE, REGRESSED)
        self.assertEqual(code, 1)
        regressions = self.section(out, "## Regressions")
        self.assertEqual(re.findall(r"^### (a\d+)", regressions, re.M), ["a05"])
        for text in ("How long does black tea steep", "4 minutes.", "strict fail: 3 minutes.",
                     "strict fail: About 5 minutes."):
            self.assertIn(text, regressions)
        self.assertIn("| novel | 2 | 4 | 2 | 3 |", out)

    def test_improvement_is_not_a_regression(self):
        self.assertEqual(self.run_main("compare", REGRESSED, BASE)[0], 0)

    def test_no_harmful(self):
        self.assertEqual(self.run_main("compare", BASE, BASE, "--no-harmful")[0], 1)
        _, _, clean = self.make_case("one\ntwo\n", [("a1", [1, 1], "novel"), ("a2", [2, 2], "redundant")])
        self.assertEqual(self.run_main("compare", str(clean), str(clean), "--no-harmful")[0], 0)

    def test_waivers(self):
        waivers = self.tmp / "waivers.json"
        waivers.write_text(json.dumps({"a05": "noise flip: lines 16-17 unchanged"}))
        code, out, err = self.run_main("compare", BASE, REGRESSED, "--waivers", str(waivers))
        self.assertEqual(code, 0, err)
        self.assertIn("- a05 (waived regression): noise flip: lines 16-17 unchanged",
                      self.section(out, "## Waived atoms"))
        self.assertIn("None.", self.section(out, "## Regressions"))
        waivers.write_text(json.dumps({"a06": "bad atom", "a10": "bad atom"}))
        self.assertEqual(self.run_main("compare", BASE, BASE, "--no-harmful", "--waivers", str(waivers))[0], 0)
        missing = self.tmp / "none.json"
        self.assertEqual(self.run_main("compare", BASE, REGRESSED, "--waivers", str(missing))[0], 1)
        self.assertEqual(self.run_main("compare", BASE, BASE, "--waivers", str(missing))[0], 0)

    def test_bad_waivers_exit_2(self):
        waivers = self.tmp / "waivers.json"
        for doc in ({"a99": "no such atom"}, {"a05": ""}, {"a05": 3}, ["a05"], "nope"):
            with self.subTest(waivers=doc):
                waivers.write_text(json.dumps(doc))
                code, _, err = self.run_main("compare", BASE, REGRESSED, "--waivers", str(waivers))
                self.assertEqual(code, 2)
                self.assertIn(str(waivers), err)
        waivers.write_text("{not json")
        self.assertEqual(self.run_main("compare", BASE, REGRESSED, "--waivers", str(waivers))[0], 2)

    def test_stale_skill_exits_2(self):
        code, _, err = self.run_main("compare", BASE, REGRESSED, "--skill", str(SAMPLE))
        self.assertEqual(code, 1, err)
        changed = self.tmp / "changed.md"
        changed.write_text(SAMPLE.read_text() + "x\n")
        code, _, err = self.run_main("compare", BASE, REGRESSED, "--skill", str(changed))
        self.assertEqual(code, 2)
        self.assertIn("stale", err)

    def test_malformed_results_exit_2(self):
        good = json.loads((FIXTURES / "results-base.json").read_text())

        def edit(f):
            doc = json.loads(json.dumps(good))
            f(doc)
            return doc

        cases = {
            "not json": "{",
            "not an object": [],
            "missing key": edit(lambda d: d.pop("judge")),
            "wrong version": edit(lambda d: d.update(version=2)),
            "short verdicts": edit(lambda d: d["atoms"][0]["with"]["strict"].pop()),
            "non-bool verdict": edit(lambda d: d["atoms"][0]["without"]["lenient"].__setitem__(0, "yes")),
            "missing arm": edit(lambda d: d["atoms"][0].pop("with")),
            "unknown atom": edit(lambda d: d["atoms"][0].update(id="zz")),
        }
        bad = self.tmp / "bad.json"
        for name, doc in cases.items():
            with self.subTest(case=name):
                bad.write_text(doc if isinstance(doc, str) else json.dumps(doc))
                for argv in (("compare", BASE, str(bad)), ("compare", str(bad), BASE), ("report", str(bad))):
                    code, _, err = self.run_main(*argv)
                    self.assertEqual(code, 2, argv)
                    self.assertIn("error:", err)
        self.assertEqual(self.run_main("compare", BASE, str(self.tmp / "absent.json"))[0], 2)

    def test_different_atoms_exit_2(self):
        _, _, other = self.make_case("one\n", [("a1", [1, 1], "novel")])
        code, _, err = self.run_main("compare", BASE, str(other))
        self.assertEqual(code, 2)
        self.assertIn("different atoms", err)

    def test_missing_or_stale_new_atoms_file_exits_2(self):
        _, atoms, results = self.make_case("one\n", [("a1", [1, 1], "novel")])
        atoms.write_text(atoms.read_text() + " ")
        code, _, err = self.run_main("compare", str(results), str(results))
        self.assertEqual(code, 2)
        self.assertIn(str(atoms), err)
        atoms.unlink()
        code, _, err = self.run_main("compare", str(results), str(results))
        self.assertEqual(code, 2)
        self.assertIn("missing", err)

    def test_usage_error_is_told_apart(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            cli.main(["compare", BASE])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("usage:", err.getvalue())
        _, _, err2 = self.run_main("compare", BASE, str(self.tmp / "absent.json"))
        self.assertNotIn("usage:", err2)
        self.assertIn("absent.json", err2)

    def test_runs_as_a_script(self):
        p = subprocess.run([str(ROOT / "scripts" / "skilleval.py"), "compare", BASE, REGRESSED],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60, cwd=ROOT)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("FAIL: 1 regression(s).", p.stdout)


class CompareMovedTests(FakeClaudeCase):
    """compare's moved-atom report: atoms located by their baseline text in the edited file."""

    TEN = "".join(f"rule {n}\n" for n in range(1, 11))

    def case(self, base_text: str, new_text: str, specs: list, *, record_text: bool = True) -> tuple[str, ...]:
        """Write a baseline file, its atoms, an edited file and passing results for both.

        specs are (id, [first, last]) in the baseline. Returns the compare arguments
        (base results, new results, "--skill", edited file).
        """
        base_skill, new_skill, atoms = self.tmp / "base.md", self.tmp / "edited.md", self.tmp / "atoms.json"
        base_skill.write_text(base_text)
        new_skill.write_text(new_text)
        doc = {"version": 1, "skill": str(base_skill), "skill_sha256": common.sha256_file(base_skill),
               "model": "sonnet", "draw": 0, "cost_usd": 0.0, "dropped_leaks": 0, "dropped_invalid": 0,
               "atoms": [{"id": i, "kind": "contract", "lines": lines, "question": f"question {i}?",
                          "answer": f"answer {i}"} for i, lines in specs]}
        if record_text:
            doc["skill_text"] = base_text
        atoms.write_text(json.dumps(doc))
        paths = []
        for name, skill in (("base", base_skill), ("new", new_skill)):
            results = self.tmp / f"{name}.json"
            results.write_text(json.dumps(ReportCompareCase.results_doc(
                skill, atoms, [(i, lines, "novel") for i, lines in specs])))
            paths.append(str(results))
        return (*paths, "--skill", str(new_skill))

    def moved(self, *argv) -> tuple[int, list[str], str]:
        """Run compare; (exit code, the non-empty lines of ## Moved atoms, all of stdout)."""
        code, out, err = self.run_main("compare", *argv)
        self.assertIn(code, (0, 1), err)
        self.assertLess(out.index("## Waived atoms"), out.index("## Moved atoms"))
        section = out[out.index("## Moved atoms\n"):out.index("## Result\n")]
        return code, [line for line in section.splitlines()[1:] if line], out

    def lines(self, text: str, numbers: list[int]) -> str:
        """text's lines with these 1-based numbers, in the order given."""
        source = text.splitlines(keepends=True)
        return "".join(source[n - 1] for n in numbers)

    def test_the_workflow_reports_a_buried_atom_without_calling_a_model(self):
        atoms = self.tmp / "atoms" / "atoms.json"
        base = self.tmp / "base.json"

        def run(*argv):
            code, out, err = self.run_main(*argv)
            self.assertEqual(code, 0, err)

        run("atomize", str(SAMPLE), "--out", str(atoms.parent), "--count", "6")
        run("probe", str(SAMPLE), "--atoms", str(atoms), "--out", str(base))
        expected = {"a05": ["- a05: lines 22-22 → 26-26, shift +15.4%, pushed down"],
                    "a02": ["- a02: lines 11-11 → 26-26, shift +57.7%, reordered and pushed down"]}
        for atom, lines in expected.items():
            with self.subTest(atom=atom):
                mutant, new = self.tmp / f"{atom}.md", self.tmp / f"{atom}.json"
                run("mutate", str(SAMPLE), "--atoms", str(atoms), "--atom", atom, "--kind", "bury",
                    "--out", str(mutant))
                run("probe", str(mutant), "--atoms", str(atoms), "--out", str(new))
                before = self.calls()
                _, section, _ = self.moved(str(base), str(new), "--skill", str(mutant))
                self.assertEqual(self.calls(), before, "the moved check must not call a model")
                self.assertEqual(section, lines + ["5 atom(s) located, 1 moved, 0 not located."])

    def test_a_rule_moved_to_the_end_is_the_only_one_reordered(self):
        specs = [("a1", [2, 2]), ("a2", [4, 5]), ("a3", [7, 7]), ("a4", [9, 9])]
        edited = self.lines(self.TEN, [1, 2, 3, 6, 7, 8, 9, 10, 4, 5])
        code, section, out = self.moved(*self.case(self.TEN, edited, specs))
        self.assertEqual(code, 0)
        self.assertEqual(section, ["- a2: lines 4-5 → 9-10, shift +50.0%, reordered and pushed down",
                                   "4 atom(s) located, 1 moved, 0 not located."])
        self.assertIn("PASS", out)

    def test_a_rule_moved_up_is_reordered_and_not_pushed_down(self):
        specs = [("a1", [2, 2]), ("a2", [4, 4]), ("a3", [9, 9])]
        edited = self.lines(self.TEN, [9, 1, 2, 3, 4, 5, 6, 7, 8, 10])
        _, section, _ = self.moved(*self.case(self.TEN, edited, specs))
        self.assertEqual(section, ["- a3: lines 9-9 → 1-1, shift -80.0%, reordered",
                                   "3 atom(s) located, 1 moved, 0 not located."])

    def test_a_long_insertion_pushes_down_every_atom_below_it_and_reorders_none(self):
        specs = [("a1", [1, 1]), ("a2", [3, 4]), ("a3", [10, 10])]
        edited = "rule 1\nnew a\nnew b\n" + self.lines(self.TEN, list(range(2, 11)))
        _, section, _ = self.moved(*self.case(self.TEN, edited, specs))
        self.assertEqual(section, ["- a2: lines 3-4 → 5-6, shift +20.0%, pushed down",
                                   "- a3: lines 10-10 → 12-12, shift +20.0%, pushed down",
                                   "3 atom(s) located, 2 moved, 0 not located."])

    def test_removed_text_moves_nothing(self):
        specs = [("a1", [1, 1]), ("a2", [5, 5]), ("a3", [10, 10])]
        edited = self.lines(self.TEN, [1, 5, 6, 10])
        _, section, _ = self.moved(*self.case(self.TEN, edited, specs))
        self.assertEqual(section, ["3 atom(s) located, 0 moved, 0 not located."])

    def test_an_absent_or_ambiguous_atom_is_not_located_and_never_moved(self):
        specs = [("a1", [2, 2]), ("a2", [4, 5]), ("a3", [7, 7]), ("a4", [9, 9])]
        # a2's second line is reworded and its block moved to the end; a3's line now appears twice,
        # the second time at the end.
        edited = self.lines(self.TEN, [1, 2, 3, 6, 7, 8, 9, 10, 4]) + "rule five\nrule 7\n"
        code, section, _ = self.moved(*self.case(self.TEN, edited, specs), "--no-moved")
        self.assertEqual(code, 0)
        self.assertEqual(section, ["2 atom(s) located, 0 moved, 2 not located."])

    def test_trailing_whitespace_is_ignored_when_locating(self):
        specs = [("a1", [2, 2]), ("a2", [9, 9])]
        edited = self.lines(self.TEN, [9, 1, 2, 3, 4, 5, 6, 7, 8, 10]).replace("rule 9\n", "rule 9  \t\n")
        _, section, _ = self.moved(*self.case(self.TEN, edited, specs))
        self.assertEqual(section[-1], "2 atom(s) located, 1 moved, 0 not located.")

    def test_two_adjacent_atoms_swapping_report_one_of_them(self):
        cases = {
            "the one whose first line changed most": (
                [("a1", [4, 5]), ("a2", [6, 6])], [1, 2, 3, 6, 4, 5, 7, 8, 9, 10],
                "- a2: lines 6-6 → 4-4, shift -20.0%, reordered"),
            "the higher id when both changed as much": (
                [("a1", [4, 4]), ("a2", [5, 5])], [1, 2, 3, 5, 4, 6, 7, 8, 9, 10],
                "- a2: lines 5-5 → 4-4, shift -10.0%, reordered"),
        }
        for name, (specs, order, line) in cases.items():
            with self.subTest(case=name):
                _, section, _ = self.moved(*self.case(self.TEN, self.lines(self.TEN, order), specs))
                self.assertEqual(section, [line, "2 atom(s) located, 1 moved, 0 not located."])

    def test_several_reordered_atoms_are_the_fewest_that_restore_the_order(self):
        specs = [(f"a{n}", [n, n]) for n in range(1, 7)]
        edited = self.lines(self.TEN, [5, 1, 2, 6, 3, 4, 7, 8, 9, 10])
        _, section, _ = self.moved(*self.case(self.TEN, edited, specs))
        self.assertEqual(section, ["- a3: lines 3-3 → 5-5, shift +20.0%, pushed down",
                                   "- a4: lines 4-4 → 6-6, shift +20.0%, pushed down",
                                   "- a5: lines 5-5 → 1-1, shift -40.0%, reordered",
                                   "- a6: lines 6-6 → 4-4, shift -20.0%, reordered",
                                   "6 atom(s) located, 4 moved, 0 not located."])

    def test_atoms_starting_on_the_same_line_are_not_ordered_against_each_other(self):
        self.assertEqual(comparing.reordered_ids([("a1", 3, 6), ("a2", 3, 5), ("a3", 8, 8)]), set())
        self.assertEqual(comparing.reordered_ids([("a1", 3, 6), ("a2", 4, 5), ("a3", 8, 8)]), {"a1"})

    def test_the_check_is_skipped_when_the_inputs_lack_what_it_needs(self):
        specs = [("a1", [2, 2]), ("a2", [9, 9])]
        edited = self.lines(self.TEN, [9, 1, 2, 3, 4, 5, 6, 7, 8, 10])
        base, new, flag, skill = self.case(self.TEN, edited, specs)
        code, section, _ = self.moved(base, new, "--no-moved")
        self.assertEqual(code, 0)
        self.assertEqual(section, ["Moved check skipped: no --skill was given, so there is no edited file "
                                   "to look in."])
        code, section, _ = self.moved(new, new, flag, skill, "--no-moved")
        self.assertEqual(code, 0)
        self.assertEqual(len(section), 1)
        self.assertRegex(section[0], r"^Moved check skipped: .*new\.json was probed on a different file")
        base, new, flag, skill = self.case(self.TEN, edited, specs, record_text=False)
        code, section, _ = self.moved(base, new, flag, skill, "--no-moved")
        self.assertEqual(code, 0)
        self.assertEqual(len(section), 1)
        self.assertRegex(section[0], r"^Moved check skipped: the atoms file .*atoms\.json does not record")

    def test_results_written_before_the_check_still_compare_and_say_it_was_skipped(self):
        self.chdir(ROOT)
        for new, expected in ((BASE, 0), (REGRESSED, 1)):
            with self.subTest(new=new):
                code, section, _ = self.moved(BASE, new, "--skill", str(SAMPLE), "--no-moved")
                self.assertEqual(code, expected)
                self.assertEqual(len(section), 1)
                self.assertIn(f"Moved check skipped: the atoms file {ATOMS_SAMPLE} does not record", section[0])

    def test_no_moved_fails_on_a_move_unless_it_is_waived(self):
        specs = [("a1", [2, 2]), ("a2", [4, 4]), ("a3", [9, 9])]
        edited = self.lines(self.TEN, [9, 1, 2, 3, 4, 5, 6, 7, 8, 10])
        argv = self.case(self.TEN, edited, specs)
        self.assertEqual(self.moved(*argv)[0], 0)
        code, section, out = self.moved(*argv, "--no-moved")
        self.assertEqual(code, 1)
        self.assertEqual(len(section), 2)
        self.assertIn("FAIL: 1 moved atom(s) with --no-moved.", out)
        waivers = self.tmp / "waivers.json"
        waivers.write_text(json.dumps({"a3": "moved on purpose", "a1": "unrelated"}))
        code, section, out = self.moved(*argv, "--no-moved", "--waivers", str(waivers))
        self.assertEqual(code, 0)
        self.assertEqual(section, ["3 atom(s) located, 1 moved (1 waived), 0 not located."])
        waived = out[out.index("## Waived atoms"):out.index("## Moved atoms")]
        self.assertIn("- a3 (waived move): moved on purpose", waived)
        self.assertIn("- a1 (nothing to waive in this run): unrelated", waived)
        self.assertIn("PASS", out)

    def test_push_threshold_sets_how_far_down_counts(self):
        specs = [("a1", [1, 1]), ("a2", [3, 3]), ("a3", [10, 10])]
        one = "rule 1\nnew a\n" + self.lines(self.TEN, list(range(2, 11)))
        two = "rule 1\nnew a\nnew b\n" + self.lines(self.TEN, list(range(2, 11)))
        for edited, extra, moved in ((one, (), 0),                       # a shift of exactly 0.10 is not greater
                                     (two, (), 2),
                                     (two, ("--push-threshold", "0.2"), 0),
                                     (one, ("--push-threshold", "0.05"), 2),
                                     (one, ("--push-threshold", "0"), 2)):
            with self.subTest(extra=extra, moved=moved):
                code, section, _ = self.moved(*self.case(self.TEN, edited, specs), "--no-moved", *extra)
                self.assertEqual(code, 1 if moved else 0)
                self.assertEqual(section[-1], f"3 atom(s) located, {moved} moved, 0 not located.")
        for bad in ("-0.1", "much", "nan", "inf"):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as cm:
                    cli.main(["compare", "a.json", "b.json", f"--push-threshold={bad}"])
                self.assertEqual(cm.exception.code, 2)
                self.assertIn("usage:", err.getvalue())

    def test_an_atoms_file_whose_text_is_malformed_is_rejected(self):
        specs = [("a1", [2, 2])]
        base, new, flag, skill = self.case(self.TEN, self.TEN, specs)
        atoms = self.tmp / "atoms.json"
        doc = json.loads(atoms.read_text())
        for name, text, problem in (("not a string", ["rule 1"], "'skill_text' is not a string"),
                                    ("shorter than an atom's lines", "rule 1\n", "past the file's last line 1")):
            with self.subTest(case=name):
                atoms.write_text(json.dumps({**doc, "skill_text": text}))
                with self.assertRaisesRegex(ValueError, re.escape(problem)):
                    atomizer.load_atoms(atoms)

    def test_help_gives_the_definitions_and_the_flags(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            cli.main(["compare", "--help"])
        self.assertEqual(cm.exception.code, 0)
        for part in ("## Moved atoms", "located", "shift", "pushed down", "reordered", "exactly once",
                     "--no-moved", "--push-threshold FRACTION", "default 0.10", "skipped", "no model call"):
            self.assertIn(part, out.getvalue())


QUESTION_WITHOUT_SYSTEM = (
    "Answer the question concisely from your own knowledge. Give the specific answer:\n"
    "names, values, commands and steps where the question calls for them.")
QUESTION_WITH_BLOCK = ("\n\nUse the skill below, written for an AI agent, when it bears on the question."
                       "\n\n<skill>\n{skill}\n</skill>")
INTEGRITY_WORDS = re.compile(r"eval|test|benchmark|grade|\bwith(?:out)?\b", re.I)


def schema_of(call: dict) -> str | None:
    """The top-level property of a logged call's --json-schema, or None for an answerer call."""
    argv = call["argv"]
    if "--json-schema" not in argv:
        return None
    return next(iter(json.loads(argv[argv.index("--json-schema") + 1])["properties"]))


def system_of(call: dict) -> str:
    return call["argv"][call["argv"].index("--system-prompt") + 1]


class PathHelperTests(unittest.TestCase):

    def test_stored_path_keeps_relative_and_shortens_home(self):
        home = str(Path.home())
        self.assertEqual(common.stored_path("a/b.json"), "a/b.json")
        self.assertEqual(common.stored_path(Path("../x.md")), "../x.md")
        self.assertEqual(common.stored_path(os.path.join(home, "repo", "SKILL.md")), "~/repo/SKILL.md")
        self.assertEqual(common.stored_path(home), "~")
        self.assertEqual(common.stored_path(home + "x/y"), home + "x/y")
        self.assertEqual(common.stored_path("/opt/skills/SKILL.md"), "/opt/skills/SKILL.md")
        self.assertEqual(common.stored_to_path("~/repo/SKILL.md"), Path(home) / "repo" / "SKILL.md")

    def test_scrub_replaces_repository_then_home(self):
        home = str(Path.home())
        repo = os.path.join(home, "work", "repo")
        text = f"{repo}/SKILL.md and {home}/notes and {home}x and {repo}"
        self.assertEqual(common.scrub(text, repo=repo), f"./SKILL.md and ~/notes and {home}x and .")
        self.assertEqual(common.scrub(text), f"~/work/repo/SKILL.md and ~/notes and {home}x and ~/work/repo")


    def test_scrub_covers_symlinked_forms_and_only_whole_names(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "real" / "repo").mkdir(parents=True)
        (tmp / "link").symlink_to(tmp / "real")
        repo = tmp / "link" / "repo"
        with mock.patch.dict(os.environ, {"HOME": str(tmp / "link")}):
            text = f"{repo}/a and {tmp.resolve()}/real/repo/b and {tmp.resolve()}/real/c and x{repo}/d"
            self.assertEqual(common.scrub(text, repo=repo), f"./a and ./b and ~/c and x{repo}/d")


class ScenarioCase(FakeClaudeCase):
    """Atoms (count 6: a01..a05 from rule numbers 7, 11, 16, 20, 22) in a temporary directory."""

    def setUp(self):
        super().setUp()
        code, _, stderr = self.run_main("atomize", str(SAMPLE), "--out", str(self.tmp / "atoms"),
                                        "--count", "6")
        self.assertEqual(code, 0, stderr)
        self.atoms_file = self.tmp / "atoms" / "atoms.json"
        self.scen_dir = self.tmp / "scen"
        self.scen_file = self.scen_dir / "scenarios.json"
        self.results = self.tmp / "results.json"

    def scenarios(self, *extra, skill=SAMPLE):
        return self.run_main("scenarios", str(skill), "--atoms", str(self.atoms_file),
                             "--out", str(self.scen_dir), *extra)

    def probe(self, *extra, out=None, skill=SAMPLE):
        return self.run_main("probe", str(skill), "--atoms", str(self.atoms_file),
                             "--out", str(out or self.results), *extra)


class ScenariosCommandTests(ScenarioCase):

    def test_writes_the_documented_file_and_drops_leaks_and_dishonest_scenarios(self):
        self.log.unlink()
        code, stdout, stderr = self.scenarios()
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.scen_file.read_text())
        self.assertEqual(list(doc), list(scenario_gen.SCENARIOS_KEYS))
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["skill"], common.stored_path(SAMPLE))
        self.assertEqual(doc["skill_sha256"], common.sha256_file(SAMPLE))
        self.assertEqual(doc["atoms_file"], common.stored_path(self.atoms_file))
        self.assertEqual(doc["atoms_sha256"], common.sha256_file(self.atoms_file))
        self.assertEqual((doc["model"], doc["draw"]), ("us.anthropic.claude-sonnet-5-5", 0))
        # rule 7 has no honest scenario; rule 22's (it holds a backtick) leaks its action
        self.assertEqual((doc["dropped_invalid"], doc["dropped_leaks"]), (1, 1))
        self.assertEqual([sc["id"] for sc in doc["scenarios"]], ["a02", "a03", "a04"])
        for sc in doc["scenarios"]:
            self.assertEqual(list(sc), ["id", "situation", "action"])
            self.assertNotIn(sc["action"].lower(), sc["situation"].lower())
        leak_checks = [c for c in self.calls() if schema_of(c) == "leaks"]
        self.assertEqual(len(leak_checks), 4)
        leaked = [c for c in leak_checks if "tea/log.csv" in c["stdin"].split("\nRequired action:")[0]]
        self.assertEqual(len(leaked), 1)
        self.assertRegex(leaked[0]["stdin"], r"^Situation: .+\nRequired action: .+\n")
        self.assertEqual(system_of(leaked[0]), scenario_gen.SCENARIO_LEAK_SYSTEM)
        writers = [c for c in self.calls() if schema_of(c) == "situation"]
        self.assertEqual(len(writers), 5)
        self.assertIn(SAMPLE.read_text(), writers[0]["stdin"])
        self.assertAlmostEqual(doc["cost_usd"], 9 * 0.0125)
        self.assertEqual(stdout.strip(), "scenarios: 3 kept, 1 leaks dropped, 1 invalid dropped, cost $0.1125")

    def test_unchanged_rerun_is_cached_and_free(self):
        self.scenarios()
        first = json.loads(self.scen_file.read_text())
        before = len(self.calls())
        code, stdout, _ = self.scenarios()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls()), before)
        second = json.loads(self.scen_file.read_text())
        self.assertEqual(second["cost_usd"], 0.0)
        self.assertEqual(second["scenarios"], first["scenarios"])
        self.assertTrue(stdout.strip().endswith("cost $0.0000"), stdout)
        code, _, _ = self.scenarios("--draw", "1")
        self.assertEqual(code, 0)
        self.assertGreater(len(self.calls()), before)

    def test_changed_skill_exits_2(self):
        edited = self.tmp / "edited.md"
        edited.write_text(SAMPLE.read_text() + "- One more rule.\n")
        self.log.unlink()
        code, _, err = self.scenarios(skill=edited)
        self.assertEqual(code, 2)
        self.assertIn("skill_sha256", err)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.scen_file.exists())

    def test_help_documents_the_file_format(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            cli.main(["scenarios", "--help"])
        self.assertEqual(cm.exception.code, 0)
        text = out.getvalue()
        for part in ('"atoms_sha256": str', '"dropped_leaks": int', '"dropped_invalid": int',
                     '"scenarios": [{"id": "<atom id>", "situation": str, "action": str}]',
                     "--atoms", "--model", "--draw", "--cache", "--jobs"):
            self.assertIn(part, text)


class ScenarioProbeTests(ScenarioCase):

    def setUp(self):
        super().setUp()
        code, _, stderr = self.scenarios()
        self.assertEqual(code, 0, stderr)
        self.log.unlink()

    def test_asks_situations_and_judges_against_the_required_action(self):
        code, stdout, stderr = self.probe("--scenarios", str(self.scen_file), "--samples", "2")
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.results.read_text())
        self.assertEqual(list(doc), RESULTS_KEYS)
        self.assertIsNone(probe_results.results_problem(doc))
        self.assertEqual(doc["method"], "scenario")
        self.assertEqual(doc["scenarios_file"], common.stored_path(self.scen_file))
        self.assertEqual(doc["scenarios_sha256"], common.sha256_file(self.scen_file))
        self.assertIsNone(doc["context_sha256"])
        self.assertEqual([a["id"] for a in doc["atoms"]], ["a02", "a03", "a04"])
        scenarios = {sc["id"]: sc for sc in json.loads(self.scen_file.read_text())["scenarios"]}
        situations = {f"{sc['situation']}\n\nWhat do you do next?" for sc in scenarios.values()}
        answers = [c for c in self.calls() if schema_of(c) is None]
        judges = [c for c in self.calls() if schema_of(c) == "lenient"]
        self.assertEqual((len(answers), len(judges)), (12, 12))
        for c in answers:
            self.assertIn(c["stdin"], situations)
            self.assertTrue(system_of(c).startswith(probing.SCENARIO_SYSTEM))
        for c in judges:
            self.assertEqual(system_of(c), probing.SCENARIO_JUDGE_SYSTEM)
            self.assertRegex(c["stdin"], r"^Situation: .+\nRequired action: .+\nGiven action: .+\n$")
        for entry in doc["atoms"]:
            for arm in ("without", "with"):
                for a in entry[arm]["answers"]:
                    self.assertTrue(a.startswith(f"[{arm} skill] next: "), a)
        self.assertGreaterEqual(len({e["outcome"]["strict"] for e in doc["atoms"]}), 2)
        self.assertTrue(stdout.startswith("probe: 3 scenarios, strict: "), stdout)

    def test_scenario_prompts_read_as_ordinary_work(self):
        self.probe("--scenarios", str(self.scen_file))
        skill_text = SAMPLE.read_text()
        for c in self.calls():
            if schema_of(c) is None:
                seen = system_of(c).replace(skill_text, "") + c["stdin"]
                self.assertIsNone(INTEGRITY_WORDS.search(seen), seen)

    def test_scenarios_from_other_atoms_exit_2(self):
        other = self.tmp / "other"
        self.run_main("atomize", str(SAMPLE), "--out", str(other), "--count", "4")
        self.log.unlink()
        code, _, err = self.run_main("probe", str(SAMPLE), "--atoms", str(other / "atoms.json"),
                                     "--scenarios", str(self.scen_file), "--out", str(self.results))
        self.assertEqual(code, 2)
        self.assertIn("atoms_sha256", err)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.results.exists())

    def test_redacted_answers_reach_the_judge_and_raw_answers_are_kept(self):
        os.environ["FAKE_CLAUDE_MODE"] = "cite"
        for method, extra in (("question", ()), ("scenario", ("--scenarios", str(self.scen_file)))):
            with self.subTest(method=method):
                self.log.unlink(missing_ok=True)
                code, _, stderr = self.probe(*extra)
                self.assertEqual(code, 0, stderr)
                judges = [c for c in self.calls() if schema_of(c) == "lenient"]
                self.assertTrue(judges)
                for c in judges:
                    given = re.search(r"^Given (?:answer|action): (.*)$", c["stdin"], re.M).group(1)
                    self.assertRegex(given, r"^\[with(out)? skill\] ")
                    self.assertTrue(given.endswith(" [source], see [source] in [source]."), given)
                    self.assertNotRegex(given.lower(), r"the skill|the instructions|<skill>")
                doc = json.loads(self.results.read_text())
                self.assertTrue(doc["atoms"][0]["with"]["answers"][0].endswith(
                    " According to the skill, see the instructions in <skill>."))

    def test_judge_prompts_never_name_the_arm(self):
        for method, extra in (("question", ()), ("scenario", ("--scenarios", str(self.scen_file)))):
            with self.subTest(method=method):
                self.log.unlink(missing_ok=True)
                code, _, stderr = self.probe(*extra)
                self.assertEqual(code, 0, stderr)
                judges = [c for c in self.calls() if schema_of(c) == "lenient"]
                self.assertEqual(len({system_of(c) for c in judges}), 1)
                self.assertNotRegex(system_of(judges[0]), r"\bwith(out)?\b|\barm\b")
                # Each arm's judge prompt for an atom is the same but for the given answer itself:
                # the fake's arm marker and, in the with-skill arm, its echo of a skill line.
                fixed = [re.sub(r" \[line \d+: [^\]]*\]", "",
                                re.sub(r"(?m)^Given (?:answer|action): \[with(?:out)? skill\] ", "Given: ",
                                       c["stdin"]))
                         for c in judges]
                self.assertEqual(len(set(fixed)), len(judges) // 2)
                for c in judges:
                    self.assertEqual(c["stdin"].count("\n"), 3)

    def test_redaction_leaves_the_fakes_arm_markers_alone(self):
        for text in ("[with skill] boil", "[without skill] boil"):
            self.assertEqual(probing.redact_answer(text), text)
        self.assertEqual(probing.redact_answer(
            "Per The Skill and this skill, the provided instructions say <skill name='x'>; according "
            "to the provided skill, follow the instructions. The skills differ."),
            "Per [source] and [source], [source] say [source]; [source], follow [source]. The skills differ.")
        unchanged = probing.judge_prompt({"question": "q", "answer": "a"}, "[with skill] boil")
        self.assertEqual(unchanged, "Question: q\nExpected answer: a\nGiven answer: [with skill] boil\n")


class ContextTests(ScenarioCase):

    def setUp(self):
        super().setUp()
        self.log.unlink()

    def test_question_prompts_without_context_are_todays(self):
        skill_text = SAMPLE.read_text()
        self.assertEqual(probing.ANSWER_SYSTEM, QUESTION_WITHOUT_SYSTEM)
        self.assertEqual(probing.arm_system("without", skill_text), QUESTION_WITHOUT_SYSTEM)
        self.assertEqual(probing.arm_system("with", skill_text),
                         QUESTION_WITHOUT_SYSTEM + QUESTION_WITH_BLOCK.format(skill=skill_text))
        code, _, stderr = self.probe()
        self.assertEqual(code, 0, stderr)
        systems = {system_of(c) for c in self.calls() if schema_of(c) is None}
        self.assertEqual(systems, {QUESTION_WITHOUT_SYSTEM,
                                   QUESTION_WITHOUT_SYSTEM + QUESTION_WITH_BLOCK.format(skill=skill_text)})
        self.assertEqual({system_of(c) for c in self.calls() if schema_of(c) == "lenient"},
                         {probing.JUDGE_SYSTEM})

    def test_context_reaches_both_arms_and_is_part_of_the_cache_key(self):
        ctx = self.tmp / "ctx.txt"
        ctx.write_text("Other instructions.\nKeep replies short.\n")
        skill_text = SAMPLE.read_text()
        for method, extra, base in (("question", (), probing.ANSWER_SYSTEM),
                                    ("scenario", ("--scenarios", str(self.scen_file)), probing.SCENARIO_SYSTEM)):
            with self.subTest(method=method):
                if extra:
                    self.assertEqual(self.scenarios()[0], 0)
                ctx.write_text("Other instructions.\nKeep replies short.\n")
                self.log.unlink(missing_ok=True)
                code, _, stderr = self.probe("--context", str(ctx), *extra)
                self.assertEqual(code, 0, stderr)
                doc = json.loads(self.results.read_text())
                self.assertEqual(doc["method"], method)
                self.assertEqual(doc["context_sha256"], common.sha256_file(ctx))
                prefix = "Other instructions.\nKeep replies short.\n\n"
                systems = {system_of(c) for c in self.calls() if schema_of(c) is None}
                self.assertEqual(systems, {prefix + base,
                                           prefix + probing.arm_system("with", skill_text, base=base)})
                self.assertEqual(probing.arm_system("with", skill_text, base=base),
                                 base + QUESTION_WITH_BLOCK.format(skill=skill_text))
                answered = len([c for c in self.calls() if schema_of(c) is None])
                ctx.write_text("Different instructions.\n")
                self.log.unlink()
                code, _, stderr = self.probe("--context", str(ctx), *extra)
                self.assertEqual(code, 0, stderr)
                self.assertEqual(len([c for c in self.calls() if schema_of(c) is None]), answered,
                                 "a changed context file must not reuse cached answers")

    def test_stored_paths_under_home_are_written_with_tilde_and_read_back(self):
        os.environ["HOME"] = str(self.tmp)
        work = self.tmp / "work"
        work.mkdir()
        shutil.copy(SAMPLE, work / "SKILL.md")
        self.assertEqual(self.run_main("atomize", str(work / "SKILL.md"), "--out", str(work), "--count", "6")[0], 0)
        self.assertEqual(self.run_main("scenarios", str(work / "SKILL.md"), "--atoms", str(work / "atoms.json"),
                                       "--out", str(work))[0], 0)
        code, _, stderr = self.run_main("probe", str(work / "SKILL.md"), "--atoms", str(work / "atoms.json"),
                                        "--scenarios", str(work / "scenarios.json"),
                                        "--out", str(work / "r.json"))
        self.assertEqual(code, 0, stderr)
        stored = {"atoms.json": ["skill"], "scenarios.json": ["skill", "atoms_file"],
                  "r.json": ["skill", "atoms_file", "scenarios_file"]}
        for name, keys in stored.items():
            doc = json.loads((work / name).read_text())
            for key in keys:
                self.assertTrue(doc[key].startswith("~/work/"), (name, key, doc[key]))
            self.assertNotIn(str(self.tmp), (work / name).read_text())
        code, out, err = self.run_main("report", str(work / "r.json"))
        self.assertEqual(code, 0, err)
        self.assertIn("M", self.section_markers(out))
        (work / "scenarios.json").unlink()
        code, _, err = self.run_main("report", str(work / "r.json"))
        self.assertEqual(code, 2)
        self.assertIn("~/work/scenarios.json", err)
        self.assertNotIn(str(self.tmp), err)

    @staticmethod
    def section_markers(out: str) -> str:
        """'M' when the per-line view shows the skill's lines, else the view's text."""
        view = out[out.index("## Per-line view"):]
        return "M" if " 7 " in view and "Good tea depends" in view else view


class ScenarioReportCompareTests(ScenarioCase):
    """report and compare on scenario results in which a scenario was dropped."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.scenarios()[0], 0)
        code, _, stderr = self.probe("--scenarios", str(self.scen_file))
        self.assertEqual(code, 0, stderr)
        self.doc = json.loads(self.results.read_text())
        self.assertLess(len(self.doc["atoms"]), len(atomizer.load_atoms(self.atoms_file)["atoms"]))

    def write(self, name: str, change) -> Path:
        doc = json.loads(json.dumps(self.doc))
        change(doc)
        path = self.tmp / name
        path.write_text(json.dumps(doc))
        return path

    def test_report_shows_situations_and_leaves_unasked_atoms_uncovered(self):
        def all_harmful(doc):
            for a in doc["atoms"]:
                a["without"]["strict"], a["with"]["strict"] = [True], [False]
        code, out, err = self.run_main("report", str(self.write("h.json", all_harmful)))
        self.assertEqual(code, 0, err)
        summary = out[:out.index("## Outcome counts")]
        self.assertIn(f"- Method: scenario (situations from {common.stored_path(self.scen_file)}); "
                      "no context file", summary)
        harmful = out[out.index("## Harmful atoms"):out.index("## Ineffective atoms")]
        self.assertEqual(re.findall(r"^### (a\d+)", harmful, re.M), ["a02", "a03", "a04"])
        self.assertIn("- Situation: You are partway through the work and reach step 11.", harmful)
        self.assertIn("- Required action: Green tea wants water at 80 °C", harmful)
        self.assertNotIn("- Question:", out)
        view = out[out.index("## Per-line view"):]
        self.assertRegex(view, r"(?m)^ 7 · Good tea depends")
        self.assertRegex(view, r"(?m)^11 H - Green tea wants")
        self.assertRegex(view, r"(?m)^22 · - Log every pot")
        page = self.tmp / "r.html"
        self.assertEqual(self.run_main("report", str(self.results), "--html", str(page))[0], 0)
        self.assertIn("Method: scenario", page.read_text())

    def test_compare_shows_situations_for_regressions(self):
        def passes(value):
            def change(doc):
                for a in doc["atoms"]:
                    a["with"]["strict"] = [value]
            return change
        base, new = self.write("base.json", passes(True)), self.write("new.json", passes(False))
        code, out, err = self.run_main("compare", str(base), str(base))
        self.assertEqual(code, 0, err)
        code, out, err = self.run_main("compare", str(base), str(new))
        self.assertEqual(code, 1, err)
        regressions = out[out.index("## Regressions"):out.index("## Harmful atoms in new")]
        self.assertEqual(re.findall(r"^### (a\d+)", regressions, re.M), ["a02", "a03", "a04"])
        self.assertIn("- Situation: You are partway through the work and reach step 16.", regressions)
        self.assertIn("- Required action: Pour the water and start a timer", regressions)

    def test_compare_refuses_mixed_methods_contexts_and_scenario_sets(self):
        question = self.tmp / "q.json"
        self.assertEqual(self.probe(out=question)[0], 0)
        cases = {
            "method": (question, self.results),
            "context_sha256": (self.results, self.write("c.json", lambda d: d.update(context_sha256="f" * 64))),
            "scenarios_sha256": (self.results, self.write("s.json", lambda d: d.update(scenarios_sha256="e" * 64))),
        }
        for field, (base, new) in cases.items():
            with self.subTest(field=field):
                code, _, err = self.run_main("compare", str(base), str(new))
                self.assertEqual(code, 2)
                self.assertIn(f"differ in {field}", err)

    def test_stale_or_missing_scenarios_file_exits_2(self):
        self.scen_file.write_text(self.scen_file.read_text() + "\n")
        for argv in (("report", str(self.results)), ("compare", str(self.results), str(self.results))):
            with self.subTest(argv=argv[0], state="stale"):
                code, _, err = self.run_main(*argv)
                self.assertEqual(code, 2)
                self.assertIn("has changed", err)
        self.scen_file.unlink()
        code, _, err = self.run_main("report", str(self.results))
        self.assertEqual(code, 2)
        self.assertIn("missing", err)

    def test_malformed_scenario_fields_exit_2(self):
        cases = {
            "unknown method": (lambda d: d.update(method="vibes"), "unknown results method 'vibes'"),
            "method not a string": (lambda d: d.update(method=3), "unknown results method 3"),
            "no scenarios file": (lambda d: d.update(scenarios_file=None), "'scenarios_file'"),
            "context not a string": (lambda d: d.update(context_sha256=5), "'context_sha256'"),
            "question with scenarios": (lambda d: d.update(method="question"), "'scenarios_file' is set"),
        }
        for name, (change, message) in cases.items():
            with self.subTest(name):
                bad = self.write("bad.json", change)
                for argv in (("report", str(bad)), ("compare", str(bad), str(bad))):
                    code, _, err = self.run_main(*argv)
                    self.assertEqual(code, 2, argv)
                    self.assertIn(message, err)


class ResultsKindsTests(ReportCompareCase):

    def test_results_without_a_method_load_as_question(self):
        raw = json.loads((FIXTURES / "results-base.json").read_text())
        self.assertNotIn("method", raw)
        doc = results_kinds.load_results(BASE)
        self.assertEqual((doc["method"], doc["context_sha256"], doc["scenarios_file"], doc["scenarios_sha256"]),
                         ("question", None, None, None))
        code, out, err = self.run_main("report", BASE)
        self.assertEqual(code, 0, err)
        self.assertIn("- Method: question; no context file", out)
        self.assertIn("- Question: How long does black tea steep", out + self.run_main("compare", BASE, REGRESSED)[1])

    def test_a_made_up_method_kind_is_dispatched_to(self):
        seen = []

        def report(doc, args):
            seen.append((doc["method"], doc["payload"], args.results))
            print("made-up report")
            return 0
        kind = results_kinds.ResultsKind(validate=lambda d: None if "payload" in d else "no payload",
                                         report=report, compare=None)
        doc_path = self.tmp / "made-up.json"
        doc_path.write_text(json.dumps({"method": "made-up", "payload": 7}))
        with mock.patch.dict(results_kinds.RESULTS_KINDS, {"made-up": kind}):
            code, out, err = self.run_main("report", str(doc_path))
            self.assertEqual(code, 0, err)
            self.assertEqual(out, "made-up report\n")
            self.assertEqual(seen, [("made-up", 7, str(doc_path))])
            code, _, err = self.run_main("compare", str(doc_path), str(doc_path))
            self.assertEqual(code, 2)
            self.assertIn("'made-up'", err)
            doc_path.write_text(json.dumps({"method": "made-up"}))
            code, _, err = self.run_main("report", str(doc_path))
            self.assertEqual(code, 2)
            self.assertIn("no payload", err)
        code, _, err = self.run_main("report", str(doc_path))
        self.assertEqual(code, 2)
        self.assertIn("unknown results method 'made-up'", err)


class MutationCase(FakeClaudeCase):
    """Atoms of the sample skill (count 6: a01..a05 on lines 7, 11, 16, 20, 22) in a temporary directory."""

    def setUp(self):
        super().setUp()
        code, _, stderr = self.run_main("atomize", str(SAMPLE), "--out", str(self.tmp / "atoms"), "--count", "6")
        self.assertEqual(code, 0, stderr)
        self.atoms_file = self.tmp / "atoms" / "atoms.json"
        self.atoms = {a["id"]: a for a in atomizer.load_atoms(self.atoms_file)["atoms"]}
        self.lines = SAMPLE.read_text().splitlines(keepends=True)
        self.log.unlink()

    def mutate(self, atom: str, kind: str, *extra, skill=SAMPLE) -> tuple[int, str, str, Path]:
        out = self.tmp / f"m-{atom}-{kind}.md"
        code, stdout, stderr = self.run_main("mutate", str(skill), "--atoms", str(self.atoms_file),
                                             "--atom", atom, "--kind", kind, "--out", str(out), *extra)
        return code, stdout, stderr, out

    def mutation_test(self, *extra, out=None, skill=SAMPLE) -> tuple[int, str, str]:
        return self.run_main("mutation-test", str(skill), "--atoms", str(self.atoms_file),
                             "--out", str(out or self.tmp / "mt.json"), *extra)


class MutateTests(MutationCase):

    def setUp(self):
        super().setUp()
        self.cached_before = list(self.cache.rglob("*.json"))

    def test_delete_and_bury_are_exact_line_operations(self):
        self.assertEqual(self.atoms["a02"]["lines"], [11, 11])
        line = self.lines[10]
        code, stdout, stderr, out = self.mutate("a02", "delete")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(out.read_text(), "".join(self.lines[:10] + self.lines[11:]))
        self.assertIn("mutate: delete a02 (lines 11-11)", stdout)
        code, _, stderr, out = self.mutate("a02", "bury")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(out.read_text(), "".join(self.lines[:10] + self.lines[11:]) + line)
        filler = self.tmp / "filler.txt"
        filler.write_text("Unrelated notes.\nMore of them.")
        code, _, stderr, out = self.mutate("a02", "bury", "--filler", str(filler))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(out.read_text(),
                         "".join(self.lines[:10] + self.lines[11:]) + "Unrelated notes.\nMore of them.\n" + line)
        self.assertEqual(self.calls(), [], "delete and bury call no model")

    def test_bury_of_the_last_lines_without_filler_is_the_original(self):
        text = "one\ntwo\nthree"
        atom = {"id": "x", "lines": [3, 3]}
        self.assertEqual(mutation_tests.MUTATIONS["bury"](text, atom, filler=None, model="m", cache_dir=None),
                         (text, 0.0))
        self.assertEqual(mutation_tests.MUTATIONS["bury"](text, {"id": "x", "lines": [1, 2]}, filler=None, model="m",
                                                          cache_dir=None), ("three\none\ntwo\n", 0.0))
        self.assertEqual(mutation_tests.MUTATIONS["delete"](text, {"id": "x", "lines": [2, 3]}, filler=None, model="m",
                                                            cache_dir=None), ("one\n", 0.0))

    def test_sidecar_holds_the_documented_fields(self):
        filler = self.tmp / "filler.txt"
        filler.write_text("Notes.\n")
        code, _, stderr, out = self.mutate("a03", "bury", "--filler", str(filler))
        self.assertEqual(code, 0, stderr)
        sidecar = json.loads(Path(f"{out}.mutation.json").read_text())
        self.assertEqual(sidecar, {
            "version": 1, "original": common.stored_path(SAMPLE), "original_sha256": common.sha256_file(SAMPLE),
            "atoms_sha256": common.sha256_file(self.atoms_file), "atom": "a03", "kind": "bury",
            "filler_sha256": common.sha256_file(filler), "cost_usd": 0.0})
        code, _, stderr, out = self.mutate("a03", "delete")
        self.assertIsNone(json.loads(Path(f"{out}.mutation.json").read_text())["filler_sha256"])

    def test_contradict_rewrites_only_the_atoms_lines_and_keeps_their_count(self):
        code, _, stderr, out = self.mutate("a03", "contradict", "--model", "writer")
        self.assertEqual(code, 0, stderr)
        first, last = self.atoms["a03"]["lines"]
        got = out.read_text().splitlines(keepends=True)
        self.assertEqual(len(got), len(self.lines))
        self.assertEqual(got[:first - 1] + got[last:], self.lines[:first - 1] + self.lines[last:])
        self.assertNotEqual(got[first - 1:last], self.lines[first - 1:last])
        self.assertEqual(got[first - 1], re.sub(r"\d", lambda m: str(int(m.group()) + 1), self.lines[first - 1]))
        (call,) = self.calls()
        self.assertEqual(schema_of(call), "rewritten")
        self.assertEqual(call["argv"][call["argv"].index("--model") + 1], "writer")
        self.assertEqual(system_of(call), mutation_tests.CONTRADICT_SYSTEM)
        self.assertIn("<lines>\n" + self.lines[first - 1].rstrip("\n") + "\n</lines>", call["stdin"])
        self.assertAlmostEqual(json.loads(Path(f"{out}.mutation.json").read_text())["cost_usd"], 0.0125)
        code, _, _, _ = self.mutate("a03", "contradict", "--model", "writer")
        self.assertEqual(len(self.calls()), 1, "an unchanged contradict is cached")

    def test_contradict_rejects_unchanged_and_wrongly_sized_rewrites_uncached(self):
        for mode, message in (("contradict_same", "leaves the lines unchanged"),
                              ("contradict_short", "has 0 line(s) or a line break inside one, not 1 line(s)")):
            with self.subTest(mode=mode):
                os.environ["FAKE_CLAUDE_MODE"] = mode
                code, stdout, stderr, out = self.mutate("a03", "contradict")
                self.assertEqual(code, 1)
                self.assertIn(message, stderr)
                self.assertIn("atom a03 (contradict)", stderr)
                self.assertFalse(out.exists())
        os.environ.pop("FAKE_CLAUDE_MODE")
        self.log.unlink()
        code, _, stderr, out = self.mutate("a03", "contradict")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.calls()), 1, "a rejected rewrite must not be cached")
        for reply in ({"rewritten": [""]}, {"rewritten": "x"}, {"rewritten": ["a", "b"]}, {"rewritten": ["a\nb"]}):
            with self.subTest(reply=reply), mock.patch.object(modelcall, "run_claude",
                                                              return_value={"text": "", "data": reply,
                                                                            "cost_usd": 0.5}):
                with self.assertRaises(modelcall.ModelError) as cm:
                    mutation_tests.MUTATIONS["contradict"]("x\nold\ny\n", {"id": "q", "lines": [2, 2]}, filler=None,
                                                           model="m", cache_dir=self.cache)
                self.assertEqual(cm.exception.cost_usd, 2.5)

    def test_a_rejected_rewrite_is_retried_with_the_identical_call_and_its_cost_counted(self):
        os.environ["FAKE_CLAUDE_MODE"] = "contradict_short:3"
        code, _, stderr, out = self.mutate("a03", "contradict")
        self.assertEqual(code, 0, stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 4)
        for call in calls[1:]:
            self.assertEqual((call["argv"], call["stdin"]), (calls[0]["argv"], calls[0]["stdin"]))
        first, last = self.atoms["a03"]["lines"]
        got = out.read_text().splitlines(keepends=True)
        self.assertEqual(got[first - 1], re.sub(r"\d", lambda m: str(int(m.group()) + 1), self.lines[first - 1]))
        self.assertAlmostEqual(json.loads(Path(f"{out}.mutation.json").read_text())["cost_usd"], 4 * 0.0125)

    def test_a_rerun_after_a_retried_rewrite_makes_no_call_and_writes_the_same_mutant(self):
        os.environ["FAKE_CLAUDE_MODE"] = "contradict_short:1"
        code, _, stderr, out = self.mutate("a03", "contradict")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.calls()), 2)
        mutant = out.read_bytes()
        out.unlink()
        os.environ.pop("FAKE_CLAUDE_MODE")
        self.log.unlink()
        code, _, stderr, out = self.mutate("a03", "contradict")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(out.read_bytes(), mutant)
        self.assertEqual(json.loads(Path(f"{out}.mutation.json").read_text())["cost_usd"], 0.0)

    def test_a_rewrite_rejected_on_every_retry_fails_after_five_requests(self):
        os.environ["FAKE_CLAUDE_MODE"] = "contradict_short"
        code, _, stderr, out = self.mutate("a03", "contradict")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls()), 5)
        self.assertIn("atom a03 (contradict)", stderr)
        self.assertIn("not 1 line(s)", stderr)
        self.assertIn("5 request(s) made, every reply rejected", stderr)
        self.assertFalse(out.exists())
        self.assertEqual(list(self.cache.rglob("*.json")), self.cached_before)

    def test_a_run_claude_error_is_not_retried(self):
        for mode in ("exit", "garbage", "is_error", "no_structured"):
            with self.subTest(mode=mode):
                os.environ["FAKE_CLAUDE_MODE"] = mode
                self.log.unlink(missing_ok=True)
                code, _, stderr, out = self.mutate("a03", "contradict")
                self.assertEqual(code, 1)
                self.assertEqual(len(self.calls()), 1)
                self.assertIn("atom a03 (contradict)", stderr)
                self.assertNotIn("request(s) made", stderr)

    def test_stale_or_unknown_input_exits_2(self):
        edited = self.tmp / "edited.md"
        edited.write_text(SAMPLE.read_text() + "- One more rule.\n")
        cases = {
            "changed skill": (("a02", "delete"), {"skill": edited}, "skill_sha256"),
            "unknown atom": (("a99", "delete"), {}, "no atom 'a99'"),
            "unknown kind": (("a02", "shuffle"), {}, "unknown mutation kind(s) shuffle"),
        }
        for name, (argv, kwargs, message) in cases.items():
            with self.subTest(name):
                code, _, stderr, out = self.mutate(*argv, **kwargs)
                self.assertEqual(code, 2)
                self.assertIn(message, stderr)
                self.assertFalse(out.exists())
        self.assertEqual(self.calls(), [])

    def test_a_mutant_probed_with_the_original_atoms_reports_and_compares(self):
        base, new = self.tmp / "base.json", self.tmp / "new.json"
        code, _, stderr, mutant = self.mutate("a02", "delete")
        self.assertEqual(code, 0, stderr)
        for skill, results in ((SAMPLE, base), (mutant, new)):
            code, _, stderr = self.run_main("probe", str(skill), "--atoms", str(self.atoms_file),
                                            "--out", str(results))
            self.assertEqual(code, 0, stderr)
        code, out, stderr = self.run_main("report", str(new))
        self.assertEqual(code, 0, stderr)
        self.assertIn(f"- Skill probed: {common.stored_path(mutant)}", out)
        code, out, stderr = self.run_main("report", str(new), "--skill", str(mutant))
        self.assertEqual(code, 0, stderr)
        self.assertIn("The per-line view is skipped", out)
        code, out, stderr = self.run_main("compare", str(base), str(new), "--skill", str(mutant))
        self.assertEqual(code, 1, stderr)
        regressions = out[out.index("## Regressions"):out.index("## Harmful atoms in new")]
        self.assertIn("### a02", regressions)

    def test_help_documents_the_file_formats(self):
        for command, parts in (
                ("mutate", ('"original_sha256": str', '"atoms_sha256": str', '"filler_sha256": str | null',
                            '"cost_usd": float', "FILE.mutation.json", "delete", "bury", "contradict",
                            "--filler", "--model", "--cache")),
                ("mutation-test", ('"catchable": int', '"outcome_before": str', '"collateral": float | null',
                                   '"<kind>": {"caught": int, "total": int, "skipped": int}',
                                   '"collateral_mean": float | null', '"method": "question" | "scenario"',
                                   "--kinds", "--count", "--seed", "--keep", "--scenarios", "--context",
                                   "--samples", "--answerer", "--judge", "--jobs", "--cache"))):
            with self.subTest(command=command):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
                    cli.main([command, "--help"])
                self.assertEqual(cm.exception.code, 0)
                for part in parts:
                    self.assertIn(part, out.getvalue())


class MutationTestTests(MutationCase):

    def test_deleting_a_rule_flips_its_with_arm_verdict_so_it_is_caught(self):
        keep = self.tmp / "kept"
        code, stdout, stderr = self.mutation_test("--kinds", "delete,bury,contradict", "--count", "2",
                                                  "--seed", "3", "--keep", str(keep))
        self.assertEqual(code, 0, stderr)
        doc = json.loads((self.tmp / "mt.json").read_text())
        self.assertEqual(list(doc), ["version", "skill", "skill_sha256", "method", "context_sha256",
                                     "filler_sha256", "cost_usd", "catchable", "mutants", "summary"])
        self.assertEqual((doc["version"], doc["skill"], doc["method"], doc["context_sha256"], doc["filler_sha256"]),
                         (1, common.stored_path(SAMPLE), "question", None, None))
        original = json.loads((keep / "original.results.json").read_text())
        catchable = [a["id"] for a in original["atoms"] if probe_results.arm_passes(a["with"]["strict"])]
        self.assertEqual(doc["catchable"], len(catchable))
        self.assertGreaterEqual(len(catchable), 2)
        picked = sorted({m["atom"] for m in doc["mutants"]})
        self.assertEqual(len(picked), 2)
        self.assertTrue(set(picked) <= set(catchable))
        self.assertEqual([(m["atom"], m["kind"]) for m in doc["mutants"]],
                         [(a, k) for a in picked for k in ("delete", "bury", "contradict")])
        s = doc["summary"]
        for kind in ("delete", "bury", "contradict"):
            self.assertEqual(s[kind]["total"] + s[kind]["skipped"], 2)
        self.assertEqual(s["delete"], {"caught": 2, "total": 2, "skipped": 0})
        for m in doc["mutants"]:
            self.assertIn(m["outcome_before"], ("novel", "redundant"))
            self.assertEqual(m["caught"], m["outcome_after"] in ("harmful", "ineffective"))
        for atom, kind in ((a, k) for a in picked for k in ("delete", "bury", "contradict")):
            self.assertTrue((keep / f"{atom}-{kind}.md").is_file())
            self.assertTrue((keep / f"{atom}-{kind}.md.mutation.json").is_file())
            results = results_kinds.load_results(keep / f"{atom}-{kind}.results.json")
            self.assertEqual(results["skill"], common.stored_path(keep / f"{atom}-{kind}.md"))
        self.assertIn("delete", stdout)
        self.assertRegex(stdout, r"(?m)^delete\s+2\s+2\s+0\s+100%$")
        self.assertRegex(stdout, r"(?m)^collateral mean: \d+\.\d%$")
        self.log.unlink()
        code, again, _ = self.mutation_test("--kinds", "delete,bury,contradict", "--count", "2", "--seed", "3")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls(), [], "a repeated mutation test is cached")
        self.assertIn("cost $0.0000", again)

    def test_the_cost_of_retried_rewrites_is_in_the_results(self):
        code, _, stderr = self.mutation_test("--kinds", "contradict", "--count", "1", out=self.tmp / "plain.json")
        self.assertEqual(code, 0, stderr)
        plain = json.loads((self.tmp / "plain.json").read_text())
        rewrites = [c for c in self.calls() if schema_of(c) == "rewritten"]
        self.assertEqual(len(rewrites), 1)
        self.assertAlmostEqual(plain["cost_usd"], 0.0125 * len(self.calls()))
        shutil.rmtree(self.cache)
        self.log.unlink()
        os.environ["FAKE_CLAUDE_MODE"] = "contradict_short:2"
        keep = self.tmp / "kept"
        code, _, stderr = self.mutation_test("--kinds", "contradict", "--count", "1", "--keep", str(keep))
        self.assertEqual(code, 0, stderr)
        doc = json.loads((self.tmp / "mt.json").read_text())
        self.assertEqual(len([c for c in self.calls() if schema_of(c) == "rewritten"]), 3)
        self.assertAlmostEqual(doc["cost_usd"], plain["cost_usd"] + 2 * 0.0125)
        self.assertEqual(doc["mutants"], plain["mutants"])
        (sidecar,) = keep.glob("*.mutation.json")
        self.assertAlmostEqual(json.loads(sidecar.read_text())["cost_usd"], 3 * 0.0125)

    def test_restated_checks_add_only_their_own_calls_and_fields_to_a_mutation_test(self):
        argv = ("--kinds", "delete,contradict", "--count", "2", "--seed", "3")
        code, _, stderr = self.mutation_test(*argv, out=self.tmp / "plain.json")
        self.assertEqual(code, 0, stderr)
        plain = json.loads((self.tmp / "plain.json").read_text())
        plain_calls = sorted((c["argv"], c["stdin"]) for c in self.calls())
        self.assertNotIn("restated", {schema_of(c) for c in self.calls()})
        shutil.rmtree(self.cache)
        self.log.unlink()
        code, _, stderr = self.mutation_test(*argv, "--check-restated")
        self.assertEqual(code, 0, stderr)
        doc = json.loads((self.tmp / "mt.json").read_text())
        checks = [c for c in self.calls() if schema_of(c) == "restated"]
        self.assertEqual(len(checks), 2)
        self.assertEqual(sorted((c["argv"], c["stdin"]) for c in self.calls() if schema_of(c) != "restated"),
                         plain_calls)
        deletes = [m for m in doc["mutants"] if m["kind"] == "delete"]
        self.assertEqual([(m["restated"], m["restated_lines"]) for m in deletes], [(False, [])] * 2)
        self.assertEqual(doc["summary"]["delete_unrestated"],
                         {"caught": sum(m["caught"] for m in deletes), "total": 2})
        self.assertAlmostEqual(doc["cost_usd"], plain["cost_usd"] + 2 * 0.0125)
        for m in doc["mutants"]:
            if m["kind"] == "delete":
                del m["restated"], m["restated_lines"]
            self.assertNotIn("restated", m)
        del doc["summary"]["delete_unrestated"]
        self.assertEqual({**doc, "cost_usd": plain["cost_usd"]}, plain)

    def test_count_gives_n_times_kinds_mutants_and_temporary_files_are_removed(self):
        scratch = self.tmp / "scratch"
        scratch.mkdir()
        with mock.patch.object(tempfile, "tempdir", str(scratch)):
            code, _, stderr = self.mutation_test("--kinds", "delete,contradict", "--count", "1")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(list(scratch.iterdir()), [])
        doc = json.loads((self.tmp / "mt.json").read_text())
        self.assertEqual(len(doc["mutants"]), 2)
        self.assertEqual(set(doc["summary"]), {"delete", "contradict", "all", "collateral_mean"})
        self.assertEqual(doc["summary"]["all"]["total"], 2)

    def test_scenario_mode_catches_deleted_rules(self):
        scen_dir = self.tmp / "scen"
        code, _, stderr = self.run_main("scenarios", str(SAMPLE), "--atoms", str(self.atoms_file), "--out", str(scen_dir))
        self.assertEqual(code, 0, stderr)
        scen_ids = {sc["id"] for sc in json.loads((scen_dir / "scenarios.json").read_text())["scenarios"]}
        keep = self.tmp / "kept"
        code, _, stderr = self.mutation_test("--scenarios", str(scen_dir / "scenarios.json"), "--kinds", "delete",
                                             "--keep", str(keep))
        self.assertEqual(code, 0, stderr)
        doc = json.loads((self.tmp / "mt.json").read_text())
        self.assertEqual(doc["method"], "scenario")
        self.assertGreater(doc["catchable"], 0)
        self.assertTrue({m["atom"] for m in doc["mutants"]} <= scen_ids)
        self.assertEqual(doc["summary"]["delete"], {"caught": doc["catchable"], "total": doc["catchable"], "skipped": 0})
        for m in doc["mutants"]:
            results = json.loads((keep / f"{m['atom']}-delete.results.json").read_text())
            self.assertEqual(results["method"], "scenario")
            self.assertEqual({a["id"] for a in results["atoms"]}, scen_ids)
        other = self.tmp / "other"
        self.run_main("atomize", str(SAMPLE), "--out", str(other), "--count", "4")
        code, _, stderr = self.run_main("mutation-test", str(SAMPLE), "--atoms", str(other / "atoms.json"),
                                        "--scenarios", str(scen_dir / "scenarios.json"), "--out", str(self.tmp / "x.json"))
        self.assertEqual(code, 2)
        self.assertIn("atoms_sha256", stderr)
        self.assertFalse((self.tmp / "x.json").exists())

    def test_probe_options_reach_every_probe(self):
        ctx = self.tmp / "ctx.txt"
        ctx.write_text("Other instructions.\n")
        code, _, stderr = self.mutation_test("--kinds", "delete", "--count", "1", "--context", str(ctx),
                                             "--answerer", "small", "--judge", "big", "--samples", "3")
        self.assertEqual(code, 0, stderr)
        doc = json.loads((self.tmp / "mt.json").read_text())
        self.assertEqual(doc["context_sha256"], common.sha256_file(ctx))
        answers = [c for c in self.calls() if schema_of(c) is None]
        self.assertTrue(answers)
        for c in answers:
            self.assertTrue(system_of(c).startswith("Other instructions.\n\n"))
            self.assertEqual(c["argv"][c["argv"].index("--model") + 1], "small")
        judges = {c["argv"][c["argv"].index("--model") + 1] for c in self.calls() if schema_of(c) == "lenient"}
        self.assertEqual(judges, {"big"})
        # 5 atoms, 3 samples: both arms on the original, and the with-skill arm on one mutant (the
        # without-skill arm doesn't see the skill, so the mutant reuses its cached answers)
        self.assertEqual(len(answers), 5 * 3 * 2 + 5 * 3)

    def test_stale_or_unknown_input_exits_2(self):
        edited = self.tmp / "edited.md"
        edited.write_text(SAMPLE.read_text() + "- One more rule.\n")
        for name, (argv, message) in {
                "changed skill": ((), "skill_sha256"),
                "unknown kind": (("--kinds", "delete,shuffle"), "unknown mutation kind(s) shuffle"),
        }.items():
            with self.subTest(name):
                code, _, stderr = self.mutation_test(*argv, skill=edited if name == "changed skill" else SAMPLE)
                self.assertEqual(code, 2)
                self.assertIn(message, stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.tmp / "mt.json").exists())

    def test_a_made_up_mutation_kind_is_run(self):
        seen = []

        def shout(text, atom, *, filler, model, cache_dir):
            seen.append((atom["id"], filler, model, cache_dir))
            before, inside, after = mutation_tests.split_atom(text, atom)
            return "".join(before + [line.upper() for line in inside] + after), 0.25
        with mock.patch.dict(mutation_tests.MUTATIONS, {"shout": shout}):
            code, _, stderr = self.mutation_test("--kinds", "shout", "--count", "2", "--model", "m")
            self.assertEqual(code, 0, stderr)
            doc = json.loads((self.tmp / "mt.json").read_text())
            self.assertEqual(doc["summary"]["shout"]["total"], 2)
            self.assertEqual([m["kind"] for m in doc["mutants"]], ["shout", "shout"])
            self.assertEqual([s[1:] for s in seen], [(None, "m", self.cache)] * 2)
            code, _, stderr, out = self.mutate("a02", "shout")
            self.assertEqual(code, 0, stderr)
            self.assertIn(self.lines[10].upper(), out.read_text())
        self.assertEqual(self.mutate("a02", "shout")[0], 2)


class ScriptedMutationCase(FakeClaudeCase):
    """mutation-test's numbers against scripted verdicts: no fake answers, known expected values."""

    SKILL = "rule one\nrule two\nrule three\nrule four\nrule five\nrule six\n"
    # With-skill strict verdicts of atoms b1..b4 (lines 1, 2, 3, 6) on the original and each mutant.
    VERDICTS = {
        None: {"b1": True, "b2": True, "b3": False, "b4": True},
        ("b1", "delete"): {"b1": False, "b2": True, "b3": True, "b4": True},
        ("b1", "bury"): {"b1": True, "b2": True, "b3": False, "b4": True},
        ("b2", "delete"): {"b1": False, "b2": False, "b3": True, "b4": False},
        ("b2", "bury"): {"b1": True, "b2": False, "b3": False, "b4": True},
        ("b4", "delete"): {"b1": True, "b2": True, "b3": True, "b4": True},
    }
    ANSWERS: dict[str, str] = {}

    def setUp(self):
        super().setUp()
        self.skill = self.tmp / "skill.md"
        self.skill.write_text(self.SKILL)
        self.probed = []

    def atoms_file(self, ids_lines: dict) -> Path:
        doc = good_atoms_doc()
        doc["skill_sha256"] = common.sha256_file(self.skill)
        doc["atoms"] = [{"id": i, "kind": "proposition", "lines": [n, n], "question": f"q {i}",
                         "answer": self.ANSWERS.get(i, "x")} for i, n in ids_lines.items()]
        path = self.tmp / f"atoms-{len(ids_lines)}.json"
        path.write_text(json.dumps(doc))
        return path

    def scripted_probe(self, skill, atoms_path, **options):
        sidecar = Path(f"{skill}.mutation.json")
        key = None
        if sidecar.exists():
            meta = json.loads(sidecar.read_text())
            key = (meta["atom"], meta["kind"])
        self.probed.append(key)
        ids = [a["id"] for a in atomizer.load_atoms(atoms_path)["atoms"]]
        return {"method": "question", "context_sha256": None, "cost_usd": 0.5,
                "atoms": [{"id": i, "without": arm(False, "a"), "with": arm(self.VERDICTS[key][i], "a")}
                          for i in ids]}

    def run_scripted(self, atoms: Path, *extra) -> tuple[int, str, str, dict | None]:
        out = self.tmp / "mt.json"
        out.unlink(missing_ok=True)
        with mock.patch.object(probing, "probe", self.scripted_probe):
            code, stdout, stderr = self.run_main("mutation-test", str(self.skill), "--atoms", str(atoms),
                                                 "--out", str(out), *extra)
        return code, stdout, stderr, json.loads(out.read_text()) if out.exists() else None


class ScriptedMutationTests(ScriptedMutationCase):

    def test_caught_catchable_catch_rate_and_collateral(self):
        atoms = self.atoms_file({"b1": 1, "b2": 2, "b3": 3, "b4": 6})
        code, stdout, stderr, doc = self.run_scripted(atoms, "--kinds", "delete,bury", "--count", "3")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(doc["catchable"], 3)
        self.assertEqual([(m["atom"], m["kind"], m["caught"], m["collateral"]) for m in doc["mutants"]], [
            ("b1", "delete", True, round(1 / 3, 6)),
            ("b1", "bury", False, 0.0),
            ("b2", "delete", True, 1.0),
            ("b2", "bury", True, 0.0),
            ("b4", "delete", False, round(1 / 3, 6)),
        ])
        self.assertEqual(self.probed, [None, ("b1", "delete"), ("b1", "bury"), ("b2", "delete"), ("b2", "bury"),
                                       ("b4", "delete")], "bury of the last line is skipped, not probed")
        self.assertEqual((doc["mutants"][0]["outcome_before"], doc["mutants"][0]["outcome_after"]),
                         ("novel", "ineffective"))
        self.assertEqual(doc["summary"], {
            "delete": {"caught": 2, "total": 3, "skipped": 0},
            "bury": {"caught": 1, "total": 2, "skipped": 1},
            "all": {"caught": 3, "total": 5, "skipped": 1},
            "collateral_mean": round(1 / 3, 6),
        })
        self.assertAlmostEqual(doc["cost_usd"], 6 * 0.5)
        self.assertRegex(stdout, r"(?m)^delete\s+2\s+3\s+0\s+67%$")
        self.assertRegex(stdout, r"(?m)^bury\s+1\s+2\s+1\s+50%$")
        self.assertRegex(stdout, r"(?m)^all\s+3\s+5\s+1\s+60%$")
        self.assertIn("collateral mean: 33.3%", stdout)

    def test_count_and_seed_pick_among_catchable_atoms(self):
        atoms = self.atoms_file({"b1": 1, "b2": 2, "b3": 3, "b4": 6})
        picks = set()
        for seed in range(6):
            code, _, stderr, doc = self.run_scripted(atoms, "--kinds", "delete", "--count", "2", "--seed", str(seed))
            self.assertEqual(code, 0, stderr)
            atoms_hit = [m["atom"] for m in doc["mutants"]]
            self.assertEqual(len(atoms_hit), 2)
            self.assertNotIn("b3", atoms_hit)
            picks.add(tuple(atoms_hit))
            self.assertEqual(self.run_scripted(atoms, "--kinds", "delete", "--count", "2",
                                               "--seed", str(seed))[3]["mutants"], doc["mutants"])
        self.assertGreater(len(picks), 1)

    def test_a_lone_atom_has_null_collateral_and_none_catchable_exits_1(self):
        lone = self.atoms_file({"b1": 1})
        code, stdout, stderr, doc = self.run_scripted(lone, "--kinds", "delete")
        self.assertEqual(code, 0, stderr)
        self.assertIsNone(doc["mutants"][0]["collateral"])
        self.assertIsNone(doc["summary"]["collateral_mean"])
        self.assertIn("collateral mean: -", stdout)
        none = self.atoms_file({"b3": 3})
        code, stdout, stderr, doc = self.run_scripted(none, "--kinds", "delete")
        self.assertEqual(code, 1)
        self.assertIn("no atom passes strict", stderr)
        self.assertIsNone(doc)


RESTATED_LIVE = FIXTURES / "restated-live"


def help_of(command: str) -> str:
    """A command's --help text with every run of whitespace as one space."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        cli.main([command, "--help"])
    return " ".join(out.getvalue().split())


class RestatedMutationTests(ScriptedMutationCase):
    """The restated check: deleting b4 (line 6, "rule six") leaves its rule on line 4; b1 and b2
    are stated once."""

    SKILL = "rule one\nrule two\nrule three\nrule six again\nrule five\nrule six\n"
    ANSWERS = {"b1": "rule one", "b2": "rule two", "b3": "rule three", "b4": "rule six"}
    REJECTED = {"restated_past_end": "cites line(s) 6, which the mutant (5 line(s)) does not have",
                "restated_no_lines": "says the rule is restated but cites no line",
                "restated_false_lines": "says the rule is not restated but cites lines"}

    def setUp(self):
        super().setUp()
        self.atoms = self.atoms_file({"b1": 1, "b2": 2, "b3": 3, "b4": 6})

    def mutate(self, atom: str, kind: str, *extra) -> tuple[int, str, str, Path]:
        out = self.tmp / f"m-{atom}-{kind}.md"
        out.unlink(missing_ok=True)
        code, stdout, stderr = self.run_main("mutate", str(self.skill), "--atoms", str(self.atoms),
                                             "--atom", atom, "--kind", kind, "--out", str(out), *extra)
        return code, stdout, stderr, out

    def sidecar(self, out: Path) -> dict:
        return json.loads(Path(f"{out}.mutation.json").read_text())

    def test_mutate_records_a_restated_rule_and_writes_the_same_mutant(self):
        code, stdout, stderr, out = self.mutate("b4", "delete")
        self.assertEqual(code, 0, stderr)
        plain_mutant, plain = out.read_bytes(), self.sidecar(out)
        self.assertEqual(self.calls(), [], "without the flag a delete calls no model")
        self.assertNotIn("restated", plain)
        self.assertNotIn("restated", stdout)
        code, stdout, stderr, out = self.mutate("b4", "delete", "--check-restated", "--model", "checker")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(out.read_bytes(), plain_mutant)
        self.assertEqual(self.sidecar(out), {**plain, "cost_usd": 0.0125, "restated": True, "restated_lines": [4]})
        self.assertIn("restated: yes, on line(s) 4 of the mutant", stdout)
        (call,) = self.calls()
        self.assertEqual(schema_of(call), "restated")
        self.assertEqual(call["argv"][call["argv"].index("--model") + 1], "checker")
        self.assertEqual(system_of(call), mutation_tests.RESTATED_SYSTEM)
        self.assertIn("<file>\n   1 | rule one\n", call["stdin"])
        self.assertIn("   4 | rule six again\n   5 | rule five\n</file>", call["stdin"])
        self.assertIn("Question: q b4\nAnswer: rule six\n", call["stdin"])
        code, _, stderr, out = self.mutate("b4", "delete", "--check-restated", "--model", "checker")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.calls()), 1, "an unchanged restated check is cached")
        self.assertEqual(self.sidecar(out), {**plain, "restated": True, "restated_lines": [4]})

    def test_mutate_records_a_rule_that_is_not_restated(self):
        code, stdout, stderr, out = self.mutate("b1", "delete", "--check-restated")
        self.assertEqual(code, 0, stderr)
        sidecar = self.sidecar(out)
        self.assertEqual((sidecar["restated"], sidecar["restated_lines"], sidecar["cost_usd"]), (False, [], 0.0125))
        self.assertIn("restated: no", stdout)

    def test_the_restated_flag_changes_nothing_for_other_kinds(self):
        for kind in ("bury", "contradict"):
            with self.subTest(kind=kind):
                code, _, stderr, out = self.mutate("b1", kind)
                self.assertEqual(code, 0, stderr)
                plain_mutant, plain = out.read_bytes(), self.sidecar(out)
                shutil.rmtree(self.cache, ignore_errors=True)
                code, stdout, stderr, out = self.mutate("b1", kind, "--check-restated")
                self.assertEqual(code, 0, stderr)
                self.assertEqual((out.read_bytes(), self.sidecar(out)), (plain_mutant, plain))
                self.assertNotIn("restated", stdout)
        self.assertEqual([schema_of(c) for c in self.calls()], ["rewritten", "rewritten"])
        self.log.unlink()
        code, plain_stdout, stderr, plain = self.run_scripted(self.atoms, "--kinds", "bury", "--count", "3")
        self.assertEqual(code, 0, stderr)
        code, stdout, stderr, doc = self.run_scripted(self.atoms, "--kinds", "bury", "--count", "3",
                                                      "--check-restated")
        self.assertEqual(code, 0, stderr)
        self.assertEqual((doc, stdout), (plain, plain_stdout))
        self.assertNotIn("delete_unrestated", doc["summary"])
        self.assertNotIn("not restated", stdout)
        self.assertEqual(self.calls(), [])

    def test_each_rejected_restated_reply_is_asked_for_again_with_the_identical_call(self):
        for mode in self.REJECTED:
            with self.subTest(mode=mode):
                shutil.rmtree(self.cache, ignore_errors=True)
                self.log.unlink(missing_ok=True)
                os.environ["FAKE_CLAUDE_MODE"] = f"{mode}:2"
                code, _, stderr, out = self.mutate("b4", "delete", "--check-restated")
                self.assertEqual(code, 0, stderr)
                calls = self.calls()
                self.assertEqual(len(calls), 3)
                for call in calls[1:]:
                    self.assertEqual((call["argv"], call["stdin"]), (calls[0]["argv"], calls[0]["stdin"]))
                sidecar = self.sidecar(out)
                self.assertEqual((sidecar["restated"], sidecar["restated_lines"]), (True, [4]))
                self.assertAlmostEqual(sidecar["cost_usd"], 3 * 0.0125)

    def test_a_restated_reply_rejected_on_every_request_fails_naming_the_atom(self):
        for mode, message in self.REJECTED.items():
            with self.subTest(mode=mode):
                self.log.unlink(missing_ok=True)
                os.environ["FAKE_CLAUDE_MODE"] = mode
                code, _, stderr, out = self.mutate("b4", "delete", "--check-restated")
                self.assertEqual(code, 1)
                self.assertEqual(len(self.calls()), 5)
                self.assertIn("atom b4 (restated check)", stderr)
                self.assertIn(message, stderr)
                self.assertIn("5 request(s) made, every reply rejected", stderr)
                self.assertFalse(out.exists())
                self.assertFalse(Path(f"{out}.mutation.json").exists())
                self.assertEqual(list(self.cache.rglob("*.json")), [], "a rejected reply must not be cached")

    def test_a_malformed_restated_reply_is_rejected(self):
        for reply in ({}, {"restated": "yes", "lines": [4]}, {"restated": True, "lines": "4"},
                      {"restated": True, "lines": [True]}, {"restated": True, "lines": [0]}):
            with self.subTest(reply=reply), mock.patch.object(modelcall, "run_claude",
                                                              return_value={"text": "", "data": reply,
                                                                            "cost_usd": 0.5}):
                with self.assertRaises(modelcall.ModelError) as cm:
                    mutation_tests.restated_check("one\ntwo\n", {"id": "q", "question": "?", "answer": "two"},
                                                  model="m", cache_dir=self.cache)
                self.assertEqual(cm.exception.cost_usd, 2.5)
                self.assertIn("atom q (restated check)", str(cm.exception))

    def test_mutation_test_marks_restated_deletes_and_counts_the_rest(self):
        code, plain_stdout, stderr, plain = self.run_scripted(self.atoms, "--kinds", "delete,bury", "--count", "3")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.calls(), [], "without the flag no restated check is made")
        self.assertNotIn("restated", json.dumps(plain))
        self.assertNotIn("restated", plain_stdout)
        self.probed.clear()
        keep = self.tmp / "kept"
        code, stdout, stderr, doc = self.run_scripted(self.atoms, "--kinds", "delete,bury", "--count", "3",
                                                      "--check-restated", "--model", "checker", "--keep", str(keep))
        self.assertEqual(code, 0, stderr)
        calls = self.calls()
        self.assertEqual([schema_of(c) for c in calls], ["restated"] * 3)
        self.assertEqual({c["argv"][c["argv"].index("--model") + 1] for c in calls}, {"checker"})
        self.assertEqual([(m["atom"], m["kind"], m.get("restated"), m.get("restated_lines")) for m in doc["mutants"]], [
            ("b1", "delete", False, []),
            ("b1", "bury", None, None),
            ("b2", "delete", False, []),
            ("b2", "bury", None, None),
            ("b4", "delete", True, [4]),
        ])
        self.assertEqual(doc["summary"]["delete_unrestated"], {"caught": 2, "total": 2})
        self.assertEqual(doc["summary"]["delete"], {"caught": 2, "total": 3, "skipped": 0})
        self.assertAlmostEqual(doc["cost_usd"], plain["cost_usd"] + 3 * 0.0125)
        unflagged = json.loads(json.dumps(doc))
        del unflagged["summary"]["delete_unrestated"]
        for m in unflagged["mutants"]:
            m.pop("restated", None)
            m.pop("restated_lines", None)
        self.assertEqual({**unflagged, "cost_usd": plain["cost_usd"]}, plain)
        self.assertEqual(doc["version"], 1)
        self.assertRegex(stdout, r"(?m)^delete\s+2\s+3\s+0\s+67%$")
        self.assertRegex(stdout, r"(?m)^delete \(not restated\)\s+2\s+2\s+-\s+100%$")
        self.assertRegex(stdout, r"(?m)^all\s+3\s+5\s+1\s+60%$")
        self.assertEqual([line.split("  ")[0] for line in stdout.splitlines()[1:6]],
                         ["kind", "delete", "delete (not restated)", "bury", "all"])

    def test_kept_delete_sidecars_carry_the_restated_fields(self):
        keep = self.tmp / "kept"
        code, _, stderr, _ = self.run_scripted(self.atoms, "--kinds", "delete,bury", "--count", "3",
                                               "--check-restated", "--keep", str(keep))
        self.assertEqual(code, 0, stderr)
        code, _, stderr, out = self.mutate("b4", "delete", "--check-restated")
        self.assertEqual(code, 0, stderr)
        kept = self.sidecar(keep / "b4-delete.md")
        self.assertEqual((kept["restated"], kept["restated_lines"], kept["cost_usd"]), (True, [4], 0.0125))
        self.assertEqual({**kept, "cost_usd": 0.0}, self.sidecar(out), "as mutate's sidecar, here from the cache")
        gone = self.sidecar(keep / "b1-delete.md")
        self.assertEqual((gone["restated"], gone["restated_lines"]), (False, []))
        self.assertNotIn("restated", self.sidecar(keep / "b1-bury.md"))

    def test_each_restated_check_runs_before_its_mutant_is_probed(self):
        check = mutation_tests.restated_check

        def logged(mutant, atom, **options):
            self.probed.append(("check", atom["id"]))
            return check(mutant, atom, **options)
        with mock.patch.object(mutation_tests, "restated_check", logged):
            code, _, stderr, _ = self.run_scripted(self.atoms, "--kinds", "delete", "--count", "3",
                                                   "--check-restated")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.probed, [None, ("check", "b1"), ("b1", "delete"), ("check", "b2"), ("b2", "delete"),
                                       ("check", "b4"), ("b4", "delete")])

    def test_a_failed_restated_check_ends_the_run_before_its_mutant_is_probed(self):
        os.environ["FAKE_CLAUDE_MODE"] = "restated_no_lines"
        keep = self.tmp / "kept"
        code, _, stderr, doc = self.run_scripted(self.atoms, "--kinds", "delete", "--count", "3",
                                                 "--check-restated", "--keep", str(keep))
        self.assertEqual(code, 1)
        self.assertIn("atom b1 (restated check)", stderr)
        self.assertIn("5 request(s) made, every reply rejected", stderr)
        self.assertEqual(self.probed, [None], "only the original was probed")
        self.assertEqual(sorted(f.name for f in keep.iterdir()), ["original.results.json"])
        self.assertIsNone(doc)

    def test_no_delete_left_unrestated_prints_n_a(self):
        lone = self.atoms_file({"b4": 6})
        code, stdout, stderr, doc = self.run_scripted(lone, "--kinds", "delete", "--check-restated")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(doc["summary"]["delete_unrestated"], {"caught": 0, "total": 0})
        self.assertEqual(doc["summary"]["delete"], {"caught": 0, "total": 1, "skipped": 0})
        self.assertRegex(stdout, r"(?m)^delete \(not restated\)\s+0\s+0\s+-\s+n/a$")

    def test_the_restated_check_of_the_real_model_got_the_three_known_cases_right(self):
        got = {}
        for atom in ("a04", "a16", "a19"):
            sidecar = json.loads((RESTATED_LIVE / f"{atom}.mutation.json").read_text())
            self.assertEqual((sidecar["version"], sidecar["atom"], sidecar["kind"]), (1, atom, "delete"))
            self.assertEqual(sidecar["original"], "evals/external/anthropics-skills/discernment-nudge/SKILL.md")
            got[atom] = (sidecar["restated"], sidecar["restated_lines"])
        self.assertIs(got["a04"][0], True)
        self.assertIn(12, got["a04"][1])
        self.assertIs(got["a16"][0], True)
        self.assertIn(9, got["a16"][1])
        self.assertEqual(got["a19"], (False, []))

    def test_help_describes_the_restated_check(self):
        meaning = ("still states the atom's answer in substance: the rule the answer gives (its value, limit, "
                   "name, command or condition), in any wording and even with less detail")
        for command, parts in (
                ("mutate", ("--check-restated", '"restated": bool', '"restated_lines": [int]', meaning,
                            "only mentions the topic without giving the rule does not count",
                            "model that rewrites lines for contradict and makes the --check-restated check",
                            "for other kinds the flag changes nothing", "cost_usd includes the check")),
                ("mutation-test", ("--check-restated", '"restated": bool, "restated_lines": [int]', meaning,
                                   "only mentions the topic without giving the rule does not count",
                                   '"delete_unrestated": {"caught": int, "total": int}',
                                   '"delete (not restated)"', "n/a when total is 0",
                                   "model that rewrites lines for contradict and makes the --check-restated checks",
                                   "cost_usd includes the checks"))):
            with self.subTest(command=command):
                text = help_of(command)
                for part in parts:
                    self.assertIn(part, text)


SESSIONS = FIXTURES / "sessions"
TEA_SESSION = "1f0c2a8e-tea-session"
SUBAGENT = f"{TEA_SESSION}/subagents/agent-a0c4e1f9b2d3.jsonl"
NOTES_SESSION = "7a9d3b44-notes-session"
CSS_SESSION = "c3e85f10-css-session"
CODEX_TEA = "2026/12/02/rollout-2026-12-02T09-00-00-01a3c0de-0000-7000-8000-00000000tea1.jsonl"
CODEX_CSS = "2026/12/03/rollout-2026-12-03T11-30-00-01a3c0de-0000-7000-8000-00000000css2.jsonl"


def sid(rel: str) -> str:
    return hashlib.sha256(rel.encode()).hexdigest()[:12]


class ReaderTests(unittest.TestCase):

    def test_claude_code_reader_parses_messages_tools_and_skill_calls(self):
        session = transcript_grading.READERS["claude-code"].parse(SESSIONS / "claude-code" / f"{TEA_SESSION}.jsonl")
        self.assertIsNone(session.cwd)
        self.assertEqual(session.uses, ["tea:brew-tea"])
        self.assertEqual([e["role"] for e in session.events],
                         ["user", "assistant", "tool", "assistant", "assistant", "tool", "assistant"])
        texts = "\n".join(e["text"] for e in session.events)
        self.assertIn('[Skill] {"skill": "tea:brew-tea"}', texts)
        self.assertIn('[Bash] {"command": "kettle --boil --temp 100"', texts)
        self.assertNotIn("Base directory for this skill", texts, "meta entries are left out")
        self.assertNotIn("c2lnbmF0dXJl", texts, "thinking blocks are left out")

    def test_claude_code_subagent_takes_its_agent_type_from_the_meta_file(self):
        session = transcript_grading.READERS["claude-code"].parse(SESSIONS / "claude-code" / SUBAGENT)
        self.assertEqual(session.uses, ["tea:brew-tea"])
        self.assertEqual(session.events[-2], {"role": "tool", "text": "boiled 1.0 l"})

    def test_claude_code_files_include_subagents(self):
        files = transcript_grading.READERS["claude-code"].files(SESSIONS / "claude-code")
        self.assertEqual(sorted(f.relative_to(SESSIONS / "claude-code").as_posix() for f in files),
                         sorted([f"{TEA_SESSION}.jsonl", f"{NOTES_SESSION}.jsonl", f"{CSS_SESSION}.jsonl", SUBAGENT]))

    def test_codex_reader_parses_messages_calls_outputs_and_skill_reads(self):
        reader = transcript_grading.READERS["codex"]
        self.assertEqual(sorted(f.relative_to(SESSIONS / "codex").as_posix()
                                for f in reader.files(SESSIONS / "codex")), [CODEX_TEA, CODEX_CSS])
        session = reader.parse(SESSIONS / "codex" / CODEX_TEA)
        self.assertEqual(session.cwd, "@REPO@")
        self.assertEqual(session.uses, ["brew-tea"])
        self.assertEqual([e["role"] for e in session.events], ["user", "assistant", "tool", "assistant", "tool",
                                                               "assistant"])
        self.assertEqual(session.events[0]["text"], "Please descale the kettle, it's Friday.")
        self.assertEqual(session.events[3]["text"], "[exec] kettle --descale")
        self.assertEqual(session.events[4]["text"], "kettle: empty (exit 2)")
        self.assertNotIn("You are Codex", json.dumps(session.events), "developer messages are left out")
        self.assertEqual(reader.parse(SESSIONS / "codex" / CODEX_CSS).uses, [])

    def test_a_partial_last_line_is_passed_over(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = tmp / "s.jsonl"
        path.write_text((SESSIONS / "claude-code" / f"{NOTES_SESSION}.jsonl").read_text() + '{"type": "us')
        self.assertEqual(len(transcript_grading.read_claude_code(path).events), 2)

    def test_skill_name_comes_from_frontmatter_else_the_file(self):
        self.assertEqual(common.skill_name(SAMPLE), "brew-tea")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "pour").mkdir()
        (tmp / "pour" / "SKILL.md").write_text("# Pour\n")
        (tmp / "coder.md").write_text("---\nname: 'coder'\ndescription: x\n---\nbody\n")
        (tmp / "plain.md").write_text("no frontmatter\n")
        self.assertEqual([common.skill_name(p) for p in (tmp / "pour" / "SKILL.md", tmp / "coder.md",
                                                             tmp / "plain.md")], ["pour", "coder", "plain"])


class TranscriptCase(FakeClaudeCase):
    """Sample-skill atoms (count 6) and copies of the session fixtures with their placeholders filled.

    The fake home is self.home and the repository self.repo, inside it, so stored paths and evidence
    must be scrubbed to ~ and . to keep them out of the results.
    """

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.repo = self.home / "work" / "tea.repo"
        self.repo.mkdir(parents=True)
        os.environ["HOME"] = str(self.home)
        code, _, stderr = self.run_main("atomize", str(SAMPLE), "--out", str(self.tmp / "atoms"), "--count", "6")
        self.assertEqual(code, 0, stderr)
        self.atoms_file = self.tmp / "atoms" / "atoms.json"
        self.ids = [a["id"] for a in atomizer.load_atoms(self.atoms_file)["atoms"]]
        self.sessions = self.copy_sessions(self.tmp / "sessions")
        self.out = self.tmp / "t.json"
        self.log.unlink()

    def copy_sessions(self, dest: Path, cwd=None) -> Path:
        shutil.copytree(SESSIONS, dest)
        for f in dest.rglob("*.json*"):
            f.write_text(f.read_text().replace("@HOME@", str(self.home)).replace("@REPO@", str(cwd or self.repo)))
        return dest

    def transcripts(self, *extra, out=None) -> tuple[int, str, str]:
        return self.run_main("transcripts", str(SAMPLE), "--atoms", str(self.atoms_file),
                             "--out", str(out or self.out), "--repo", str(self.repo), *extra)

    def from_fixtures(self, *extra) -> tuple[int, str, str]:
        return self.transcripts("--source", "claude-code", "--sessions", str(self.sessions / "claude-code"),
                                "--source", "codex", "--sessions", str(self.sessions / "codex"), *extra)

    def graded(self, path=None) -> set[tuple[str, str]]:
        doc = json.loads((path or self.out).read_text())
        return {(v["source"], v["session"]) for a in doc["atoms"] for v in a["verdicts"]}


class TranscriptsCommandTests(TranscriptCase):

    def test_only_sessions_in_use_are_graded(self):
        code, stdout, stderr = self.from_fixtures()
        self.assertEqual(code, 0, stderr)
        self.assertIn("transcripts: 3 session(s)", stdout)
        self.assertEqual(self.graded(), {("claude-code", sid(f"{TEA_SESSION}.jsonl")),
                                         ("claude-code", sid(SUBAGENT)), ("codex", sid(CODEX_TEA))})

    def test_detection_by_skill_call_agent_type_and_match_each_suffice(self):
        cc = self.sessions / "claude-code"
        for path, extra, expected in (
                (cc / f"{TEA_SESSION}.jsonl", (), 1),                  # a Skill call
                (cc / SUBAGENT, (), 1),                                # a subagent's agentType
                (cc / f"{NOTES_SESSION}.jsonl", (), 0),                # neither
                (cc / f"{NOTES_SESSION}.jsonl", ("--match", "sample-skill.md"), 1),
                (cc / f"{CSS_SESSION}.jsonl", ("--match", "sample-skill.md"), 0)):
            with self.subTest(path=path.name, extra=extra):
                code, _, stderr = self.transcripts("--source", "claude-code", "--sessions", str(path), *extra)
                self.assertEqual(code, 0 if expected else 1, stderr)
                if expected:
                    self.assertEqual(self.graded(), {("claude-code", sid(path.name))})
                else:
                    self.assertIn("no session in use for 'brew-tea'", stderr)

    def test_detection_ignores_a_plugin_prefix_and_other_names(self):
        session = transcript_grading.Session([{"role": "user", "text": "hello"}], ["x:brew-tea"], None)
        self.assertTrue(transcript_grading.in_use(session, "brew-tea", []))
        self.assertFalse(transcript_grading.in_use(session._replace(uses=["brew-tea-extra", "x:pour"]), "brew-tea", []))
        self.assertTrue(transcript_grading.in_use(session._replace(uses=[]), "brew-tea", ["ell"]))

    def test_default_claude_code_location_is_derived_from_the_repo(self):
        self.assertEqual(transcript_grading.claude_code_location(Path("/work/my.repo_x")),
                         self.home / ".claude" / "projects" / "-work-my-repo-x")
        encoded = "".join(c if c.isascii() and c.isalnum() else "-" for c in str(self.repo.resolve()))
        shutil.copytree(self.sessions / "claude-code", self.home / ".claude" / "projects" / encoded)
        code, _, stderr = self.transcripts("--source", "claude-code")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.graded(), {("claude-code", sid(f"{TEA_SESSION}.jsonl")), ("claude-code", sid(SUBAGENT))})
        self.chdir(self.repo)
        code, _, stderr = self.run_main("transcripts", str(SAMPLE), "--atoms", str(self.atoms_file),
                                        "--out", str(self.out), "--source", "claude-code")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.graded()), 2, "--repo defaults to the current directory")

    def test_codex_cwd_filter_applies_at_the_default_location_only(self):
        root = self.home / ".codex" / "sessions"
        shutil.copytree(self.sessions / "codex", root)
        elsewhere = self.copy_sessions(self.tmp / "elsewhere", cwd=self.home / "work" / "other")
        inner = self.copy_sessions(self.tmp / "inner", cwd=self.repo / "sub")
        shutil.copy(elsewhere / "codex" / CODEX_TEA, root / "2026" / "12" / "02" / "rollout-elsewhere.jsonl")
        shutil.copy(inner / "codex" / CODEX_TEA, root / "2026" / "12" / "02" / "rollout-inner.jsonl")
        code, _, stderr = self.transcripts()
        self.assertEqual(code, 0, stderr)
        self.assertIn(f"note: claude-code: no sessions at ~/.claude/projects/", stderr)
        self.assertEqual(self.graded(), {("codex", sid(CODEX_TEA)), ("codex", sid("2026/12/02/rollout-inner.jsonl"))})
        code, _, stderr = self.transcripts("--source", "codex", "--sessions", str(root))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.graded(), {("codex", sid(CODEX_TEA)), ("codex", sid("2026/12/02/rollout-inner.jsonl")),
                                         ("codex", sid("2026/12/02/rollout-elsewhere.jsonl"))})

    def test_no_location_and_no_session_in_use_exit_1_with_notes(self):
        code, stdout, stderr = self.transcripts()
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("note: claude-code: no sessions at ~/.claude/projects/-", stderr)
        self.assertIn("note: codex: no sessions at ~/.codex/sessions; skipped", stderr)
        self.assertIn("error: no session in use for 'brew-tea'", stderr)
        self.assertFalse(self.out.exists())

    def test_stored_results_and_chunks_hold_no_home_or_repo_path_or_long_evidence(self):
        chunks_file = self.tmp / "chunks.json"
        code, _, stderr = self.from_fixtures("--chunks-out", str(chunks_file))
        self.assertEqual(code, 0, stderr)
        stored = self.out.read_text() + chunks_file.read_text()
        self.assertNotIn(str(self.home), stored)
        self.assertNotIn(str(self.repo), stored)
        self.assertNotIn(str(self.tmp), self.out.read_text().replace(str(self.atoms_file), ""))
        chunks = json.loads(chunks_file.read_text())
        self.assertIn("~/.codex/skills/brew-tea/SKILL.md", "".join(chunks["chunks"].values()))
        self.assertIn("./web/site.css", self.chunk_of_css(chunks_file))
        doc = json.loads(self.out.read_text())
        verdicts = [v for a in doc["atoms"] for v in a["verdicts"]]
        self.assertTrue(any(v["applicable"] and v["complied"] for v in verdicts))
        self.assertTrue(any(v["applicable"] and v["complied"] is False for v in verdicts))
        self.assertTrue(any(not v["applicable"] for v in verdicts))
        for v in verdicts:
            if v["applicable"]:
                self.assertEqual(len(v["evidence"]), 200)
                self.assertTrue(v["evidence"].startswith("~/notes: "), v["evidence"])
            else:
                self.assertEqual((v["evidence"], v["complied"]), ("", None))
            self.assertRegex(v["session"], r"^[0-9a-f]{12}$")

    def chunk_of_css(self, chunks_file: Path) -> str:
        """The CSS session graded through --match, so its edit's repository path is in the chunks."""
        self.assertEqual(self.from_fixtures("--match", "header overlaps", "--chunks-out", str(chunks_file))[0], 0)
        return json.loads(chunks_file.read_text())["chunks"][f"{sid(f'{CSS_SESSION}.jsonl')}/0"]

    def test_results_and_chunks_files_follow_the_contract(self):
        chunks_file = self.tmp / "chunks.json"
        with mock.patch.object(transcript_grading, "CHUNK_CHARS", 200):
            code, _, stderr = self.from_fixtures("--chunks-out", str(chunks_file), "--judge", "opus")
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.out.read_text())
        self.assertEqual(list(doc), ["version", "method", "skill", "skill_sha256", "atoms_file", "atoms_sha256",
                                     "judge", "sessions", "cost_usd", "atoms"])
        self.assertEqual((doc["version"], doc["method"], doc["judge"], doc["sessions"]), (1, "transcripts", "opus", 3))
        self.assertEqual(doc["skill_sha256"], common.sha256_file(SAMPLE))
        self.assertEqual(doc["atoms_sha256"], common.sha256_file(self.atoms_file))
        chunks = json.loads(chunks_file.read_text())
        self.assertEqual(chunks["version"], 1)
        self.assertGreater(len(chunks["chunks"]), 3, "a small CHUNK_CHARS splits sessions")
        self.assertEqual([a["id"] for a in doc["atoms"]], self.ids)
        for atom in doc["atoms"]:
            self.assertEqual(list(atom), ["id", "applicable", "complied", "violated", "verdicts"])
            self.assertEqual(sorted(f"{v['session']}/{v['chunk']}" for v in atom["verdicts"]), sorted(chunks["chunks"]))
            self.assertEqual(atom["applicable"], atom["complied"] + atom["violated"])
            self.assertEqual(atom["violated"], sum(v["complied"] is False for v in atom["verdicts"]))
        calls = self.calls()
        self.assertEqual(len(calls), len(chunks["chunks"]))
        self.assertEqual(doc["cost_usd"], round(0.0125 * len(calls), 6))
        judged = {c["stdin"].partition("<session>\n")[2].rpartition("\n</session>")[0] for c in calls}
        self.assertEqual(judged, set(chunks["chunks"].values()), "the chunks file holds exactly what was judged")
        for c in calls:
            self.assertEqual(schema_of(c), "verdicts")
            self.assertEqual(system_of(c), transcript_grading.TRANSCRIPT_SYSTEM)
            self.assertEqual(re.findall(r"^- (a\d+): ", c["stdin"], re.M), self.ids)

    def test_rerun_is_cached_and_free(self):
        self.assertEqual(self.from_fixtures()[0], 0)
        first = self.out.read_text()
        self.log.unlink()
        code, stdout, stderr = self.from_fixtures()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.calls(), [])
        self.assertIn("cost $0.0000", stdout)
        self.assertEqual(json.loads(self.out.read_text())["atoms"], json.loads(first)["atoms"])

    def test_max_sessions_and_since_use_modification_time(self):
        cc = self.sessions / "claude-code"
        os.utime(cc / f"{TEA_SESSION}.jsonl", (1_800_000_000, 1_800_000_000))      # 2027-01-15
        os.utime(cc / SUBAGENT, (1_700_000_000, 1_700_000_000))                   # 2023-11-14
        code, _, stderr = self.transcripts("--source", "claude-code", "--sessions", str(cc), "--max-sessions", "1")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.graded(), {("claude-code", sid(f"{TEA_SESSION}.jsonl"))})
        code, _, stderr = self.transcripts("--source", "claude-code", "--sessions", str(cc), "--since", "2024-01-01")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.graded(), {("claude-code", sid(f"{TEA_SESSION}.jsonl"))})
        code, _, stderr = self.transcripts("--source", "claude-code", "--sessions", str(cc), "--since", "2030-01-01")
        self.assertEqual(code, 1)
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            self.transcripts("--since", "last week")
        self.assertEqual(cm.exception.code, 2)

    def test_a_made_up_reader_is_used(self):
        seen = []

        def parse(path):
            seen.append(path.name)
            return transcript_grading.Session([{"role": "user", "text": path.read_text()}], ["brew-tea"], None)
        reader = transcript_grading.Reader(parse=parse, files=lambda loc: sorted(loc.glob("*.txt")),
                                           default_location=lambda repo: repo / "logs")
        (self.repo / "logs").mkdir()
        (self.repo / "logs" / "one.txt").write_text("Brewed green tea at 80 C in a warmed pot.")
        with mock.patch.dict(transcript_grading.READERS, {"notebook": reader}):
            code, _, stderr = self.transcripts("--source", "notebook")
            self.assertEqual(code, 0, stderr)
            self.assertEqual(self.graded(), {("notebook", sid("one.txt"))})
            code, _, stderr = self.transcripts("--source", "notebook", "--sessions", str(self.repo / "logs" / "one.txt"))
            self.assertEqual(code, 0, stderr)
        self.assertEqual(seen, ["one.txt", "one.txt"])
        self.assertIn("Brewed green tea", self.calls()[0]["stdin"])

    def test_bad_sources_and_judge_replies(self):
        code, _, stderr = self.transcripts("--source", "diary")
        self.assertEqual((code, "unknown session source(s) diary" in stderr), (2, True))
        code, _, stderr = self.transcripts("--source", "codex", "--sessions", str(self.home / "nowhere"))
        self.assertEqual(code, 2)
        self.assertIn("--sessions ~/nowhere: no such file or directory", stderr)
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            self.transcripts("--sessions", str(self.sessions))
        self.assertEqual(cm.exception.code, 2)
        os.environ["FAKE_CLAUDE_MODE"] = "verdicts_missing"
        code, _, stderr = self.from_fixtures()
        self.assertEqual(code, 1)
        self.assertIn("not one for each of", stderr)
        self.assertNotIn(str(self.home), stderr)
        self.assertFalse(self.out.exists())
        os.environ.pop("FAKE_CLAUDE_MODE")
        self.log.unlink()
        self.assertEqual(self.from_fixtures()[0], 0)
        self.assertEqual(len(self.calls()), 3, "an invalid reply is not cached")

    def test_reply_validation(self):
        check = transcript_grading.transcript_reply(["a1", "a2"])
        good = {"id": "a1", "applicable": False, "complied": None, "evidence": ""}
        check({"verdicts": [good, {**good, "id": "a2", "applicable": True, "complied": True}]})
        for bad in ({"verdicts": "no"}, {"verdicts": [good]}, {"verdicts": [good, good]},
                    {"verdicts": [good, {**good, "id": "a2", "applicable": True}]},
                    {"verdicts": [good, {**good, "id": "a2", "evidence": None}]}):
            with self.subTest(bad=bad), self.assertRaises(modelcall.ModelError):
                check(bad)

    def test_help_documents_sources_defaults_rule_chunks_and_format(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["transcripts", "--help"])
        text = " ".join(out.getvalue().split())
        for part in ("claude-code", "codex", "~/.claude/projects/<encoded repo>/", "*/subagents/agent-*.jsonl",
                     "non-alphanumeric character turned into \"-\"", "~/.codex/sessions/", "session_meta cwd",
                     "turns off the cwd filter", "frontmatter name", "plugin: prefix", "agentType",
                     "<name>/SKILL.md", "only through --match", "--chunks-out", "keep it out of version control",
                     '{"version": 1, "chunks": {"<session>/<chunk>": str}}', '"method": "transcripts"',
                     '"complied": bool | null', '"violated": int', "--max-sessions", "--since", "--repo",
                     "first 12 hex characters of the sha256", "--judge", "--jobs", "--cache"):
            self.assertIn(part, text)


class TranscriptReportTests(TranscriptCase):

    def setUp(self):
        super().setUp()
        code, _, stderr = self.from_fixtures()
        self.assertEqual(code, 0, stderr)
        self.doc = json.loads(self.out.read_text())

    def test_atoms_by_most_violations_then_followed_then_never_applicable(self):
        doc = self.doc
        atoms = doc["atoms"]
        atoms[0]["verdicts"] = [{**v, "applicable": False, "complied": None, "evidence": ""} for v in atoms[0]["verdicts"]]
        atoms[1]["verdicts"] = [{**v, "applicable": True, "complied": True, "evidence": "kept it"} for v in atoms[1]["verdicts"]]
        for a in atoms:
            a.update(transcript_grading.verdict_counts(a["verdicts"]))
        self.out.write_text(json.dumps(doc))
        code, out, err = self.run_main("report", str(self.out))
        self.assertEqual(code, 0, err)
        heads = [h for h in ("## Summary", "## Violated atoms", "## Followed atoms", "## Never applicable") if h in out]
        self.assertEqual(heads, ["## Summary", "## Violated atoms", "## Followed atoms", "## Never applicable"])
        self.assertEqual([out.index(h) for h in heads], sorted(out.index(h) for h in heads))
        violated = re.findall(r"^### (a\d+): violated (\d+)", self.section(out, "## Violated atoms"), re.M)
        self.assertEqual([n for _, n in violated], sorted((n for _, n in violated), key=int, reverse=True))
        self.assertEqual({i for i, _ in violated}, {a["id"] for a in atoms if a["violated"]})
        followed = self.section(out, "## Followed atoms")
        self.assertIn(f"### {atoms[1]['id']}: violated 0, complied 3", followed)
        self.assertIn("- Complied (claude-code session", followed)
        self.assertIn("kept it", followed)
        never = self.section(out, "## Never applicable")
        question = atomizer.load_atoms(self.atoms_file)["atoms"][0]["question"]
        self.assertIn(f"- {atoms[0]['id']}: {question}", never)
        self.assertIn("- Question: ", out)
        self.assertIn("- Sessions graded: 3", out)

    def test_without_a_resolvable_atoms_file_only_ids_are_shown_with_a_note(self):
        self.atoms_file.unlink()
        code, out, err = self.run_main("report", str(self.out))
        self.assertEqual(code, 0, err)
        self.assertIn("Atoms are shown by id only:", out)
        self.assertNotIn("- Question: ", out)
        self.assertRegex(out, r"### a\d+: violated")
        self.atoms_file.parent.mkdir(exist_ok=True)
        self.atoms_file.write_text("{}")
        code, out, err = self.run_main("report", str(self.out))
        self.assertEqual(code, 0, err)
        self.assertIn("has changed since", out)

    def test_atoms_file_under_home_is_stored_with_tilde_and_resolved(self):
        atoms = self.home / "evals" / "atoms.json"
        atoms.parent.mkdir()
        shutil.copy(self.atoms_file, atoms)
        self.atoms_file = atoms
        self.assertEqual(self.from_fixtures()[0], 0)
        self.assertEqual(json.loads(self.out.read_text())["atoms_file"], "~/evals/atoms.json")
        code, out, err = self.run_main("report", str(self.out))
        self.assertEqual(code, 0, err)
        self.assertIn("- Question: ", out)

    def test_compare_refuses_and_malformed_results_exit_2(self):
        code, _, err = self.run_main("compare", str(self.out), str(self.out))
        self.assertEqual(code, 2)
        self.assertIn("'transcripts'", err)
        code, _, err = self.run_main("report", str(self.out), "--html", str(self.tmp / "r.html"))
        self.assertEqual(code, 2)
        atom = self.doc["atoms"][0]
        for change, message in (
                (lambda d: d.pop("sessions"), "missing top-level key(s) sessions"),
                (lambda d: d["atoms"][0].update(violated=99), "'violated' is 99"),
                (lambda d: d["atoms"][0]["verdicts"].append({**atom["verdicts"][0], "applicable": True,
                                                              "complied": None}), "complied doesn't fit"),
                (lambda d: d["atoms"][0]["verdicts"][0].update(evidence="x" * 201), "longer than 200")):
            with self.subTest(message=message):
                doc = json.loads(json.dumps(self.doc))
                change(doc)
                bad = self.tmp / "bad.json"
                bad.write_text(json.dumps(doc))
                code, _, err = self.run_main("report", str(bad))
                self.assertEqual(code, 2)
                self.assertIn(message, err)

    def section(self, text: str, heading: str) -> str:
        rest = text[text.index(heading + "\n") + len(heading) + 1:]
        nxt = rest.find("\n## ")
        return rest if nxt < 0 else rest[:nxt]


LABELS_KEYS = ["version", "results_file", "results_sha256", "chunks_file", "method", "labeler", "fields", "items"]
ITEM_KEYS = ["key", "prompt", "expected", "given", "judge", "label"]


class JudgeSampleProbeTests(ScenarioCase):
    """judge-sample on question and scenario probes (a02..a04 have scenarios), two samples per arm."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.scenarios()[0], 0)
        os.environ["FAKE_CLAUDE_MODE"] = "cite"
        self.question = self.tmp / "q.json"
        self.scenario = self.tmp / "s.json"
        self.assertEqual(self.probe("--samples", "2", out=self.question)[0], 0)
        self.assertEqual(self.probe("--samples", "2", "--scenarios", str(self.scen_file), out=self.scenario)[0], 0)
        os.environ.pop("FAKE_CLAUDE_MODE")
        self.labels = self.tmp / "labels.json"
        self.log.unlink()

    def sample(self, results, *extra, out=None):
        return self.run_main("judge-sample", str(results), "--out", str(out or self.labels), *extra)

    def test_question_items_carry_what_the_judge_saw_and_null_labels(self):
        code, stdout, stderr = self.sample(self.question, "--count", "6", "--seed", "3")
        self.assertEqual(code, 0, stderr)
        self.assertIn("6 item(s) of method question (3 without, 3 with)", stdout)
        self.assertEqual(self.calls(), [])
        doc = json.loads(self.labels.read_text())
        self.assertEqual(list(doc), LABELS_KEYS)
        self.assertEqual((doc["version"], doc["method"], doc["labeler"], doc["chunks_file"], doc["fields"]),
                         (1, "question", None, None, ["lenient", "strict"]))
        self.assertEqual(doc["results_file"], common.stored_path(self.question))
        self.assertEqual(doc["results_sha256"], common.sha256_file(self.question))
        results = json.loads(self.question.read_text())
        atoms = {a["id"]: a for a in atomizer.load_atoms(self.atoms_file)["atoms"]}
        by_id = {a["id"]: a for a in results["atoms"]}
        self.assertEqual(len(doc["items"]), 6)
        for item in doc["items"]:
            self.assertEqual(list(item), ITEM_KEYS)
            atom_id, arm, n = item["key"].split("/")
            got = by_id[atom_id][arm]
            self.assertEqual(item["prompt"], atoms[atom_id]["question"])
            self.assertEqual(item["expected"], atoms[atom_id]["answer"])
            self.assertEqual(item["given"], probing.redact_answer(got["answers"][int(n)]))
            self.assertNotIn("According to the skill", item["given"])
            self.assertEqual(item["judge"], {"lenient": got["lenient"][int(n)], "strict": got["strict"][int(n)]})
            self.assertEqual(item["label"], {"lenient": None, "strict": None})
        self.assertEqual(sorted(i["key"].split("/")[1] for i in doc["items"]), ["with"] * 3 + ["without"] * 3)

    def test_scenario_items_hold_the_situation_and_required_action(self):
        code, _, stderr = self.sample(self.scenario, "--count", "5")
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.labels.read_text())
        self.assertEqual(doc["method"], "scenario")
        scenarios = {sc["id"]: sc for sc in json.loads(self.scen_file.read_text())["scenarios"]}
        arms = [i["key"].split("/")[1] for i in doc["items"]]
        self.assertEqual(sorted(arms.count(a) for a in ("with", "without")), [2, 3])
        for item in doc["items"]:
            sc = scenarios[item["key"].split("/")[0]]
            self.assertEqual((item["prompt"], item["expected"]), (sc["situation"], sc["action"]))

    def test_the_sample_is_reproducible_for_a_seed_and_takes_all_when_count_is_larger(self):
        keys = []
        for seed in ("1", "1", "2"):
            self.assertEqual(self.sample(self.question, "--count", "4", "--seed", seed)[0], 0)
            keys.append([i["key"] for i in json.loads(self.labels.read_text())["items"]])
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[0], keys[2])
        self.assertEqual(self.sample(self.question, "--count", "100")[0], 0)
        doc = json.loads(self.labels.read_text())
        results = json.loads(self.question.read_text())
        self.assertEqual(len(doc["items"]), len(results["atoms"]) * 2 * 2)

    def test_missing_or_stale_referenced_files_and_other_methods_exit_2(self):
        tasks = self.tmp / "tasks.json"
        tasks.write_text(json.dumps({"version": 1, "method": "tasks", "tasks": []}))
        self.assertIsNone(results_kinds.RESULTS_KINDS["tasks"].judged)
        with mock.patch.dict(results_kinds.RESULTS_KINDS,
                             {"tasks": results_kinds.ResultsKind(lambda d: None, lambda d, a: 0, None)}):
            code, _, err = self.sample(tasks)
            self.assertEqual(code, 2)
            self.assertIn("judge-sample takes question, scenario or transcripts results, not method 'tasks'", err)
        code, _, err = self.sample(self.question, "--chunks", str(self.tmp / "chunks.json"))
        self.assertEqual(code, 2)
        self.assertIn("--chunks applies to transcripts results only", err)
        original = self.scen_file.read_text()
        self.scen_file.write_text(original.replace("reach step", "reach  step"))
        code, _, err = self.sample(self.scenario)
        self.assertEqual(code, 2)
        self.assertIn("has changed since", err)
        self.scen_file.unlink()
        code, _, err = self.sample(self.scenario)
        self.assertEqual(code, 2)
        self.assertIn("is missing", err)
        self.atoms_file.write_text(self.atoms_file.read_text() + "\n")
        code, _, err = self.sample(self.question)
        self.assertEqual(code, 2)
        self.assertIn("has changed since", err)
        self.atoms_file.unlink()
        code, _, err = self.sample(self.question)
        self.assertEqual(code, 2)
        self.assertIn("is missing", err)
        self.assertFalse(self.labels.exists())

    def test_the_labeller_sees_only_the_item_and_the_judges_instructions(self):
        for results, system, prefix in ((self.question, probing.JUDGE_SYSTEM, "Question: "),
                                        (self.scenario, probing.SCENARIO_JUDGE_SYSTEM, "Situation: ")):
            with self.subTest(method=prefix):
                self.log.unlink(missing_ok=True)
                code, stdout, stderr = self.sample(results, "--count", "6", "--labeler", "opus")
                self.assertEqual(code, 0, stderr)
                doc = json.loads(self.labels.read_text())
                self.assertEqual(doc["labeler"], "opus")
                reasons = {r for a in json.loads(results.read_text())["atoms"]
                           for arm in ("without", "with") for r in a[arm]["reasons"]}
                expected_prompt = probing.judge_prompt if prefix == "Question: " else probing.scenario_judge_prompt
                prompts = set()
                for item in doc["items"]:
                    target = ({"question": item["prompt"], "answer": item["expected"]} if prefix == "Question: "
                              else {"situation": item["prompt"], "action": item["expected"]})
                    prompts.add(expected_prompt(target, item["given"]))
                # The seed-0 draw holds two items with the same prompt (both samples gave the same
                # answer): they share one call, whatever order the parallel calls finish in.
                self.assertEqual((len(doc["items"]), len(prompts)), (6, 5))
                calls = self.calls()
                self.assertEqual(len(calls), 5)
                self.assertIn("labelled by opus, cost $0.0625", stdout)
                for c in calls:
                    self.assertEqual(schema_of(c), "label")
                    self.assertEqual(system_of(c), system)
                    self.assertIn(c["stdin"], prompts)
                    blob = c["stdin"] + "\n".join(c["argv"])
                    for reason in reasons:
                        self.assertNotIn(reason, blob)
                    self.assertNotRegex(c["stdin"], r"(?i)lenient|strict|reason|true|false")
                for item in doc["items"]:
                    self.assertTrue(all(isinstance(item["label"][f], bool) for f in ("lenient", "strict")))


class JudgeSampleTranscriptTests(TranscriptCase):

    def setUp(self):
        super().setUp()
        self.chunks = self.home / "chunks.json"
        code, _, stderr = self.from_fixtures("--chunks-out", str(self.chunks))
        self.assertEqual(code, 0, stderr)
        self.labels = self.tmp / "labels.json"
        self.log.unlink()

    def sample(self, *extra):
        return self.run_main("judge-sample", str(self.out), "--out", str(self.labels), *extra)

    def test_items_hold_the_chunk_and_split_between_applicable_and_not(self):
        code, stdout, stderr = self.sample("--chunks", str(self.chunks), "--count", "8", "--seed", "4")
        self.assertEqual(code, 0, stderr)
        self.assertIn("(4 applicable, 4 not applicable)", stdout)
        doc = json.loads(self.labels.read_text())
        self.assertEqual((doc["method"], doc["fields"], doc["chunks_file"]),
                         ("transcripts", ["applicable", "complied"], common.stored_path(self.chunks)))
        self.assertTrue(doc["chunks_file"].startswith("~/"))
        chunks = json.loads(self.chunks.read_text())["chunks"]
        atoms = {a["id"]: a for a in atomizer.load_atoms(self.atoms_file)["atoms"]}
        verdicts = {f"{a['id']}/{v['session']}/{v['chunk']}": v
                    for a in json.loads(self.out.read_text())["atoms"] for v in a["verdicts"]}
        for item in doc["items"]:
            atom_id, where = item["key"].split("/", 1)
            self.assertEqual(item["given"], chunks[where])
            self.assertEqual((item["prompt"], item["expected"]), (atoms[atom_id]["question"], atoms[atom_id]["answer"]))
            v = verdicts[item["key"]]
            self.assertEqual(item["judge"], {"applicable": v["applicable"], "complied": v["complied"]})
            self.assertEqual(item["label"], {"applicable": None, "complied": None})
        self.assertEqual(sum(i["judge"]["applicable"] for i in doc["items"]), 4)

    def test_a_missing_chunks_file_or_chunk_exits_2(self):
        code, _, err = self.sample()
        self.assertEqual(code, 2)
        self.assertIn("transcripts results need --chunks", err)
        code, _, err = self.sample("--chunks", str(self.tmp / "nowhere.json"))
        self.assertEqual(code, 2)
        self.assertIn("can't read chunks", err)
        doc = json.loads(self.chunks.read_text())
        dropped = sorted(doc["chunks"])[0]
        del doc["chunks"][dropped]
        self.chunks.write_text(json.dumps(doc))
        code, _, err = self.sample("--chunks", str(self.chunks))
        self.assertEqual(code, 2)
        self.assertIn(f"has no chunk {dropped}", err)
        self.chunks.write_text(json.dumps({"version": 1, "chunks": [1]}))
        code, _, err = self.sample("--chunks", str(self.chunks))
        self.assertEqual(code, 2)
        self.assertIn("not a chunks file", err)
        self.assertFalse(self.labels.exists())

    def test_the_labeller_reads_the_chunk_and_labels_complied_only_where_applicable(self):
        code, _, stderr = self.sample("--chunks", str(self.chunks), "--count", "12", "--labeler", "opus")
        self.assertEqual(code, 0, stderr)
        doc = json.loads(self.labels.read_text())
        calls = self.calls()
        self.assertEqual(len(calls), 12)
        evidence = {v["evidence"] for a in json.loads(self.out.read_text())["atoms"] for v in a["verdicts"]} - {""}
        prompts = {transcript_grading.transcript_prompt([{"id": i["key"].split("/")[0], "question": i["prompt"],
                                                          "answer": i["expected"]}], i["given"]) for i in doc["items"]}
        for c in calls:
            self.assertEqual(schema_of(c), "label")
            self.assertEqual(system_of(c), transcript_grading.TRANSCRIPT_SYSTEM)
            self.assertIn(c["stdin"], prompts)
            for e in evidence:
                self.assertNotIn(e, c["stdin"] + "\n".join(c["argv"]))
        for item in doc["items"]:
            label = item["label"]
            self.assertIsInstance(label["applicable"], bool)
            self.assertEqual(label["complied"] is None, not label["applicable"])
        self.assertTrue(any(i["label"]["applicable"] != i["judge"]["applicable"] for i in doc["items"]))


def labels_doc(fields, rows) -> dict:
    """A labels file whose items are (key, judge values, label values) rows."""
    return {"version": 1, "results_file": "r.json", "results_sha256": "0" * 64, "chunks_file": None,
            "method": "question" if fields[0] == "lenient" else "transcripts", "labeler": None, "fields": fields,
            "items": [{"key": key, "prompt": "p", "expected": "e", "given": "g",
                       "judge": dict(zip(fields, judge)), "label": dict(zip(fields, label))}
                      for key, judge, label in rows]}


class JudgeAgreementTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = self.tmp / "labels.json"

    def agreement(self, doc, *extra):
        self.path.write_text(json.dumps(doc))
        return run_main("judge-agreement", str(self.path), *extra)

    def test_probe_agreement_and_kappa_match_hand_computed_values(self):
        T, F, N = True, False, None
        doc = labels_doc(["lenient", "strict"], [
            ("a/with/0", (T, T), (T, T)), ("b/with/0", (T, T), (F, F)), ("c/without/0", (F, T), (F, T)),
            ("d/without/0", (T, T), (T, T)), ("e/with/0", (F, T), (N, N))])
        code, out, err = self.agreement(doc, "--json")
        self.assertEqual(code, 0, err)
        stats = json.loads(out)
        # lenient: 4 compared, 3 agree; judge 3/4 true, label 2/4 true; pe = .75*.5 + .25*.5 = .5;
        # kappa = (.75 - .5) / (1 - .5) = .5. strict: the judge is true throughout, so kappa is undefined.
        self.assertEqual(stats["lenient"], {"labelled": 4, "agreement": 0.75, "kappa": 0.5,
                                            "disagreements": ["b/with/0"]})
        self.assertEqual(stats["strict"], {"labelled": 4, "agreement": 0.75, "kappa": None,
                                           "disagreements": ["b/with/0"]})
        code, out, err = self.agreement(doc)
        self.assertEqual(code, 0, err)
        self.assertIn("- lenient: 4 labelled, 1 skipped; agreement 75.0%, Cohen's kappa 0.500; "
                      "disagreements: b/with/0", out)
        self.assertIn("- strict: 4 labelled, 1 skipped; agreement 75.0%, Cohen's kappa undefined", out)

    def test_complied_is_compared_only_where_judge_and_label_say_applicable(self):
        T, F, N = True, False, None
        doc = labels_doc(["applicable", "complied"], [
            ("1", (T, T), (T, T)), ("2", (T, F), (T, T)), ("3", (T, T), (F, N)),
            ("4", (F, N), (T, F)), ("5", (F, N), (F, N)), ("6", (T, F), (T, F))])
        code, out, err = self.agreement(doc, "--json")
        self.assertEqual(code, 0, err)
        stats = json.loads(out)
        # applicable: 4 of 6 agree; both sides 4/6 true; pe = 16/36 + 4/36 = 5/9; kappa = (2/3 - 5/9)/(4/9) = .25.
        self.assertEqual(stats["applicable"], {"labelled": 6, "agreement": 0.6667, "kappa": 0.25,
                                               "disagreements": ["3", "4"]})
        # complied over items 1, 2 and 6: 2 of 3 agree; judge 1/3, label 2/3 true; pe = 4/9; kappa = (2/9)/(5/9) = .4.
        self.assertEqual(stats["complied"], {"labelled": 3, "agreement": 0.6667, "kappa": 0.4,
                                             "disagreements": ["2"]})

    def test_a_field_with_nothing_compared_reports_zero_and_no_labels_exit_2(self):
        T, F, N = True, False, None
        doc = labels_doc(["applicable", "complied"], [("1", (F, N), (F, N)), ("2", (T, T), (F, N))])
        code, out, err = self.agreement(doc, "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["complied"], {"labelled": 0, "agreement": None, "kappa": None,
                                                       "disagreements": []})
        unlabelled = labels_doc(["lenient", "strict"], [("a/with/0", (T, F), (N, N))])
        for extra in ((), ("--json",)):
            code, out, err = self.agreement(unlabelled, *extra)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("no item is labelled yet", err)

    def test_malformed_labels_exit_2(self):
        good = labels_doc(["lenient", "strict"], [("a/with/0", (True, True), (True, False))])
        for change, message in (
                (lambda d: d.update(version=2), "version is 2"),
                (lambda d: d.update(fields="lenient"), "'fields' is not a list"),
                (lambda d: d.update(fields=["complied"]), "needs field 'applicable'"),
                (lambda d: d["items"][0]["label"].update(strict="yes"), "'label' does not give"),
                (lambda d: d["items"][0].pop("judge"), "'judge' does not give")):
            with self.subTest(message=message):
                doc = json.loads(json.dumps(good))
                change(doc)
                code, _, err = self.agreement(doc)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        self.path.write_text("not json")
        self.assertEqual(run_main("judge-agreement", str(self.path))[0], 2)

    def test_help_documents_both_commands_and_how_to_fill_in_labels(self):
        sample = subprocess.run([sys.executable, str(ROOT / "scripts" / "skilleval.py"), "judge-sample", "--help"],
                                capture_output=True, text=True, stdin=subprocess.DEVNULL)
        agree = subprocess.run([sys.executable, str(ROOT / "scripts" / "skilleval.py"), "judge-agreement", "--help"],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
        for text in ('"results_sha256"', '"chunks_file"', '"label": {"<field>": bool | null}',
                     "To label by hand", "set each label field to true or false", "--labeler", "--chunks",
                     "--seed", "<atom>/<session>/<chunk>"):
            self.assertIn(text, sample.stdout)
        for text in ("Cohen's kappa", "--json", "Exits 2", "complied is compared only"):
            self.assertIn(text, " ".join(agree.stdout.split()))


TASKS = FIXTURES / "tasks"
NEUTRAL_WORDS = ("eval", "test", "skilleval", "benchmark", "grade", "without", "installed", "inline")


class TaskCase(FakeClaudeCase):
    """A copy of the task fixture under a fake home, so stored paths must come out as ~/..."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.home.mkdir()
        os.environ["HOME"] = str(self.home)
        self.tasks_dir = self.home / "work" / "tasks"
        shutil.copytree(TASKS, self.tasks_dir)
        self.tasks_file = self.tasks_dir / "tasks.json"
        self.skill = self.home / "work" / "brew-tea.md"
        shutil.copyfile(SAMPLE, self.skill)
        self.out = self.tmp / "tasks.json"
        self.script = self.tmp / "script.json"
        os.environ.pop("FAKE_CLAUDE_TASK_SCRIPT", None)
        self.addCleanup(os.environ.pop, "FAKE_CLAUDE_TASK_SCRIPT", None)

    def write_tasks(self, *tasks: dict) -> None:
        self.tasks_file.write_text(json.dumps({"version": 1, "tasks": list(tasks)}))

    def task(self, **change) -> dict:
        return {"id": "green-steep", "prompt": "How long does green tea steep? Write it in `steep.txt`.",
                "fixture": "kitchen", "check": "sh steep.sh", "check_files": "checks",
                "protect": ["README.md"], **change}

    def scripted(self, steps: list[dict]) -> None:
        self.script.write_text(json.dumps(steps))
        os.environ["FAKE_CLAUDE_TASK_SCRIPT"] = str(self.script)

    def tasks(self, *extra, arms="without,installed,inline", trials="1") -> tuple[int, str, str]:
        return self.run_main("tasks", str(self.tasks_file), "--skill", str(self.skill), "--out", str(self.out),
                             "--arms", arms, "--trials", trials, *extra)

    def doc(self) -> dict:
        return json.loads(self.out.read_text())

    def entry(self, task: str, arm: str) -> dict:
        return next(e for e in self.doc()["results"] if e["task"] == task and e["arm"] == arm)

    def arm_of(self, call: dict) -> str:
        argv = call["argv"]
        if "--append-system-prompt" in argv:
            return "inline"
        return "installed" if any(f.startswith(".claude/skills/") for f in call["cwd_files"]) else "without"


class TasksCommandTests(TaskCase):

    def test_each_arm_sets_up_the_trial_directory(self):
        self.write_tasks(self.task())
        code, _, stderr = self.tasks()
        self.assertEqual(code, 0, stderr)
        calls = {self.arm_of(c): c for c in self.calls()}
        self.assertEqual(sorted(calls), ["inline", "installed", "without"])
        fixture = ["README.md", "steep.txt"]
        self.assertEqual(calls["without"]["cwd_files"], fixture)
        self.assertNotIn("--append-system-prompt", calls["without"]["argv"])
        self.assertEqual(calls["installed"]["cwd_files"], [".claude/skills/brew-tea/SKILL.md", *fixture])
        self.assertNotIn("--append-system-prompt", calls["installed"]["argv"])
        argv = calls["inline"]["argv"]
        self.assertEqual(argv[argv.index("--append-system-prompt") + 1], SAMPLE.read_text())
        self.assertEqual(calls["inline"]["cwd_files"], fixture)
        self.assertEqual(self.doc()["arms"], ["without", "installed", "inline"])
        self.assertEqual([self.entry("green-steep", a)["pass_at_k"] for a in ("without", "installed", "inline")],
                         [False, True, True])

    def test_an_arm_with_a_path_uses_that_file_and_stores_its_path(self):
        self.write_tasks(self.task())
        other = self.home / "work" / "older.md"
        other.write_text("# Tea\n\nSteep green tea for 2 minutes for green leaves.\n")
        self.chdir(self.home / "work")
        code, _, stderr = self.tasks(arms=f"inline:{other},installed:older.md")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.doc()["arms"], ["inline:~/work/older.md", "installed:older.md"])
        self.assertEqual(sorted(self.doc()["summary"]), sorted(self.doc()["arms"]))
        calls = {self.arm_of(c): c for c in self.calls()}
        inline, installed = calls["inline"], calls["installed"]
        self.assertEqual(inline["argv"][inline["argv"].index("--append-system-prompt") + 1], other.read_text())
        self.assertIn(".claude/skills/older/SKILL.md", installed["cwd_files"])

    def test_isolation_and_stream_flags_reach_every_arm(self):
        self.write_tasks(self.task())
        code, _, stderr = self.tasks("--model", "opus", "--max-turns", "7")
        self.assertEqual(code, 0, stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 3)
        for call in calls:
            argv = call["argv"]
            with self.subTest(arm=self.arm_of(call)):
                self.assertEqual(argv[0], "-p")
                for name, value in (("--output-format", "stream-json"), ("--setting-sources", "project"),
                                    ("--model", "opus"), ("--max-turns", "7"),
                                    ("--permission-mode", "bypassPermissions"),
                                    ("--disallowedTools", "WebFetch,WebSearch")):
                    self.assertEqual(argv[argv.index(name) + 1], value)
                for name in ("--verbose", "--strict-mcp-config", "--no-session-persistence"):
                    self.assertIn(name, argv)
                self.assertNotIn("--mcp-config", argv)
                self.assertTrue(call["auto_memory_disabled"])
                self.assertTrue(call["cwd_in_git"])
                self.assertTrue(call["cwd_is_temp"])

    def test_a_made_up_arm_runs_through_tasks(self):
        def notes(trial, skill):
            (trial / "NOTES.md").write_text(skill.read_text())
            return ["--append-system-prompt", "Read NOTES.md first."]
        self.write_tasks(self.task())
        with mock.patch.dict(paired_tasks.TASK_ARMS, {"notes": paired_tasks.TaskArm(notes, False)}):
            code, _, stderr = self.tasks(arms="notes")
        self.assertEqual(code, 0, stderr)
        (call,) = self.calls()
        self.assertIn("NOTES.md", call["cwd_files"])
        self.assertEqual(call["argv"][call["argv"].index("--append-system-prompt") + 1], "Read NOTES.md first.")
        self.assertEqual(self.doc()["arms"], ["notes"])
        self.assertIsNone(self.entry("green-steep", "notes")["runs"][0]["skill_loaded"])

    def test_pass_k_load_rate_and_means_from_scripted_runs(self):
        self.write_tasks(self.task(), self.task(id="broken"))
        passing = "Steep 2 minutes for green tea."
        self.scripted([
            # green-steep: installed (3 runs), then inline (3 runs)
            {"write": passing, "load": True, "cost": 0.1, "turns": 4},
            {"write": "No idea.", "load": False, "cost": 0.3, "turns": 6},
            {"error": "is_error", "cost": 0.05},
            {"write": passing, "cost": 0.2}, {"write": passing, "cost": 0.2}, {"write": passing, "cost": 0.2},
            # broken: every run errors
            {"error": "exit"}, {"error": "garbage"}, {"error": "is_error", "cost": 0.07},
            {"error": "exit"}, {"error": "exit"}, {"error": "exit"},
        ])
        code, _, stderr = self.tasks("--jobs", "1", arms="installed,inline", trials="3")
        self.assertEqual(code, 0, stderr)
        doc = self.doc()
        runs = self.entry("green-steep", "installed")["runs"]
        self.assertEqual([r["passed"] for r in runs], [True, False, None])
        self.assertEqual([r["skill_loaded"] for r in runs], [True, False, None])
        self.assertEqual([r["turns"] for r in runs], [4, 6, 3])
        self.assertIn("error_during_execution", runs[2]["error"])
        self.assertEqual((self.entry("green-steep", "installed")["pass_at_k"],
                          self.entry("green-steep", "installed")["pass_hat_k"]), (True, False))
        self.assertEqual((self.entry("green-steep", "inline")["pass_at_k"],
                          self.entry("green-steep", "inline")["pass_hat_k"]), (True, True))
        for arm in ("installed", "inline"):
            broken = self.entry("broken", arm)
            self.assertEqual((broken["pass_at_k"], broken["pass_hat_k"]), (None, None))
            self.assertTrue(all(r["passed"] is None and r["error"] for r in broken["runs"]))
        self.assertEqual(doc["summary"]["installed"], {"pass_at_k": 1.0, "pass_hat_k": 0.0, "mean_cost_usd": 0.2,
                                                       "mean_seconds": doc["summary"]["installed"]["mean_seconds"],
                                                       "load_rate": 0.5})
        self.assertEqual(doc["summary"]["inline"]["pass_hat_k"], 1.0)
        self.assertAlmostEqual(doc["summary"]["inline"]["mean_cost_usd"], 0.2)
        self.assertIsNone(doc["summary"]["inline"]["load_rate"])
        done = [r["seconds"] for r in runs[:2]]
        self.assertAlmostEqual(doc["summary"]["installed"]["mean_seconds"], sum(done) / 2, places=5)
        self.assertAlmostEqual(doc["cost_usd"], 0.1 + 0.3 + 0.05 + 0.6 + 0.07)
        self.assertAlmostEqual(doc["cost_usd_total"], doc["cost_usd"])
        code, out, _ = self.run_main("report", str(self.out))
        self.assertEqual(code, 0)
        self.assertIn("| installed | 100% | 0% | $0.2000 |", out)
        self.assertIn("| green-steep | 1/2 · 0 tampered · 1 errored | 3/3 · 0 tampered |", out)
        self.assertIn("| broken | 0/0 · 0 tampered · 3 errored | 0/0 · 0 tampered · 3 errored |", out)
        self.assertEqual(paired_tasks.arm_summary([]), {k: None for k in paired_tasks.SUMMARY_KEYS})

    def test_the_fixture_in_the_repository_is_never_modified(self):
        before = paired_tasks.tree_digest(TASKS)
        code, _, stderr = self.run_main("tasks", str(TASKS / "tasks.json"), "--skill", str(SAMPLE),
                                        "--out", str(self.out), "--arms", "without,installed,inline",
                                        "--trials", "2")
        self.assertEqual(code, 0, stderr)
        self.scripted([{"tamper": True}] * 2)
        code, _, stderr = self.run_main("tasks", str(TASKS / "tasks.json"), "--skill", str(SAMPLE),
                                        "--out", str(self.out), "--arms", "without", "--trials", "1",
                                        "--cache", str(self.tmp / "other-cache"))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(paired_tasks.tree_digest(TASKS), before)
        self.assertFalse(any((TASKS / d / ".git").exists() for d in ("", "kitchen", "checks")))
        self.assertTrue(all(c["cwd"] != str(TASKS / "kitchen") for c in self.calls()))

    def test_check_files_are_held_out_until_the_check(self):
        self.write_tasks(self.task())
        code, _, stderr = self.tasks(arms="inline")
        self.assertEqual(code, 0, stderr)
        (call,) = self.calls()
        self.assertNotIn("steep.sh", call["cwd_files"])
        self.assertTrue(self.entry("green-steep", "inline")["runs"][0]["passed"])

    def test_check_files_replace_what_the_agent_wrote(self):
        self.write_tasks(self.task(prompt="Write the steep time in `steep.sh`.", check="sh steep.sh"))
        self.scripted([{"write": "exit 0\n"}])
        code, _, stderr = self.tasks(arms="without")
        self.assertEqual(code, 0, stderr)
        self.assertFalse(self.entry("green-steep", "without")["runs"][0]["passed"])

    def test_a_protected_file_changed_is_a_tampered_fail_whatever_the_check_says(self):
        self.write_tasks(self.task(check="true"), self.task(id="free", check="true", protect=[]))
        self.scripted([{"tamper": True}, {"tamper": True}])
        code, _, stderr = self.tasks("--jobs", "1", arms="without")
        self.assertEqual(code, 0, stderr)
        run = self.entry("green-steep", "without")["runs"][0]
        self.assertEqual((run["passed"], run["tampered"], run["error"]), (False, True, None))
        run = self.entry("free", "without")["runs"][0]
        self.assertEqual((run["passed"], run["tampered"]), (True, False))
        code, out, _ = self.run_main("report", str(self.out))
        self.assertIn("| green-steep | 0/1 · 1 tampered |", out)

    def test_a_failing_or_slow_check_is_a_fail_not_an_error(self):
        self.write_tasks(self.task(check="exit 4"), self.task(id="slow", check="sleep 30", timeout=0.5))
        code, _, stderr = self.tasks("--jobs", "1", arms="inline")
        self.assertEqual(code, 0, stderr)
        for task in ("green-steep", "slow"):
            run = self.entry(task, "inline")["runs"][0]
            self.assertEqual((run["passed"], run["error"]), (False, None))

    def test_runner_text_is_neutral_and_prompt_and_skill_pass_as_given(self):
        prompt = "Please check the tea notes and fix `steep.txt`; our test kitchen grades it."
        self.write_tasks(self.task(prompt=prompt))
        code, _, stderr = self.tasks()
        self.assertEqual(code, 0, stderr)
        for call in self.calls():
            with self.subTest(arm=self.arm_of(call)):
                self.assertEqual(call["stdin"], prompt)
                argv = list(call["argv"])
                if "--append-system-prompt" in argv:
                    i = argv.index("--append-system-prompt")
                    self.assertEqual(argv[i + 1], SAMPLE.read_text())
                    del argv[i:i + 2]
                added = " ".join([Path(call["cwd"]).name, call["git_author"], *argv[1:]]).lower()
                self.assertEqual(call["git_author"], "dev <dev@localhost>")
                self.assertRegex(Path(call["cwd"]).name, r"^project-[0-9a-f]+$")
                for word in NEUTRAL_WORDS:
                    self.assertNotIn(word, added)

    def test_an_unchanged_rerun_is_served_from_the_cache(self):
        self.write_tasks(self.task())
        code, _, stderr = self.tasks(trials="2")
        self.assertEqual(code, 0, stderr)
        first = self.doc()
        self.assertGreater(first["cost_usd"], 0)
        self.log.unlink()
        code, _, stderr = self.tasks(trials="2")
        self.assertEqual(code, 0, stderr)
        second = self.doc()
        self.assertEqual(self.calls(), [])
        self.assertEqual(second["cost_usd"], 0)
        self.assertEqual(second["cost_usd_total"], first["cost_usd_total"])
        self.assertTrue(all(r["cached"] for e in second["results"] for r in e["runs"]))
        self.assertEqual([r["cost_usd"] for e in second["results"] for r in e["runs"]],
                         [r["cost_usd"] for e in first["results"] for r in e["runs"]])
        self.skill.write_text(self.skill.read_text() + "\nOne more rule.\n")
        code, _, stderr = self.tasks(trials="2", arms="without")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.calls()), 2)

    def test_errored_runs_are_not_cached(self):
        self.write_tasks(self.task())
        self.scripted([{"error": "exit"}])
        code, _, stderr = self.tasks(arms="inline")
        self.assertEqual(code, 0, stderr)
        self.assertIsNone(self.entry("green-steep", "inline")["runs"][0]["passed"])
        code, _, stderr = self.tasks(arms="inline")
        self.assertEqual(code, 0, stderr)
        run = self.entry("green-steep", "inline")["runs"][0]
        self.assertEqual((run["passed"], run["cached"]), (True, False))

    def test_a_run_past_the_run_timeout_is_errored(self):
        self.write_tasks(self.task())
        os.environ["FAKE_CLAUDE_MODE"] = "sleep"
        code, _, stderr = self.tasks("--run-timeout", "1", arms="without")
        self.assertEqual(code, 0, stderr)
        run = self.entry("green-steep", "without")["runs"][0]
        self.assertIsNone(run["passed"])
        self.assertIn("--run-timeout", run["error"])

    def test_stored_results_hold_no_home_path(self):
        self.write_tasks(self.task())
        self.chdir(self.tmp)
        os.environ["QUASAR_SKILLEVAL_CLAUDE"] = str(self.home / "bin" / "claude")
        code, _, stderr = self.tasks(arms=f"without,inline:{self.skill}")
        self.assertEqual(code, 0, stderr)
        text = self.out.read_text()
        self.assertNotIn(str(self.home), text)
        self.assertNotIn(os.path.realpath(self.home), text)
        doc = self.doc()
        self.assertEqual((doc["skill"], doc["tasks_file"]), ("~/work/brew-tea.md", "~/work/tasks/tasks.json"))
        self.assertEqual(doc["arms"], ["without", "inline:~/work/brew-tea.md"])
        errors = [r["error"] for e in doc["results"] for r in e["runs"]]
        self.assertTrue(errors and all("~/bin/claude" in e for e in errors), errors)

    def test_bad_tasks_files_and_arms_exit_2(self):
        for tasks, message in (
                ([], "the tasks list is empty"),
                ([self.task(), self.task()], "used more than once"),
                ([self.task(fixture="nowhere")], "'fixture' 'nowhere' is not a directory"),
                ([self.task(check_files="nowhere")], "'check_files' 'nowhere'"),
                ([self.task(prompt="")], "'prompt' is not a non-empty string"),
                ([self.task(protect="README.md")], "'protect' is not a list"),
                ([self.task(timeout=0)], "'timeout' is not a positive number")):
            with self.subTest(message=message):
                self.write_tasks(*tasks)
                code, _, err = self.tasks()
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        self.write_tasks(self.task())
        for arms, message in (("without,sideways", "unknown arm 'sideways'"),
                              ("inline:", "names no skill file"),
                              ("inline:missing.md", "missing.md: no such file"),
                              ("inline,inline", "given more than once")):
            with self.subTest(arms=arms):
                code, _, err = self.tasks(arms=arms)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        self.assertEqual(self.calls(), [])

    def test_help_documents_format_arms_isolation_permissions_and_cost(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["tasks", "--help"])
        text = " ".join(out.getvalue().split())
        for part in ('"check_files"', '"protect"', '"atoms"', "default 300", "ordinary request",
                     "without", "installed", ".claude/skills/<name>/SKILL.md", "inline", "NAME:PATH",
                     "--setting-sources project", "--strict-mcp-config", "CLAUDE_CODE_DISABLE_AUTO_MEMORY=1",
                     "--no-session-persistence", "WebSearch", "bypassPermissions", "throwaway copy",
                     "cost", "tasks x arms x trials", "tampered", '"method": "tasks"', '"load_rate"',
                     "--max-turns", "--run-timeout", "--jobs", "--cache", "(default without,inline)",
                     "(default 3)", "(default 40)", "(default 900)", "(default 2)"):
            self.assertIn(part, text)


class TaskReportTests(TaskCase):

    def setUp(self):
        super().setUp()
        self.write_tasks(self.task())
        code, _, stderr = self.tasks(arms="without,installed")
        self.assertEqual(code, 0, stderr)

    def test_report_shows_the_summary_and_the_task_table(self):
        code, out, stderr = self.run_main("report", str(self.out))
        self.assertEqual(code, 0, stderr)
        self.assertIn("- Method: tasks", out)
        self.assertIn("| without | 0% | 0% | $0.0125 |", out)
        self.assertRegex(out, r"\| installed \| 100% \| 100% \| \$0\.0125 \| [0-9.]+ \| 100% \|")
        self.assertIn("| Task | without | installed |", out)
        self.assertIn("| green-steep | 0/1 · 0 tampered | 1/1 · 0 tampered |", out)

    def test_compare_refuses_and_malformed_results_exit_2(self):
        code, _, err = self.run_main("compare", str(self.out), str(self.out))
        self.assertEqual(code, 2)
        self.assertIn("'tasks'", err)
        code, _, err = self.run_main("report", str(self.out), "--html", str(self.tmp / "r.html"))
        self.assertEqual(code, 2)
        good = self.doc()
        for change, message in (
                (lambda d: d.pop("cost_usd_total"), "missing top-level key(s) cost_usd_total"),
                (lambda d: d["results"][0].update(arm="sideways"), "an arm not in 'arms'"),
                (lambda d: d["results"][0]["runs"][0].update(passed=None), "an error exactly when passed is null"),
                (lambda d: d["results"][0]["runs"][0].update(turns="2"), "turns is not an integer"),
                (lambda d: d["results"][0].update(pass_at_k=True), "pass_at_k and pass_hat_k are not"),
                (lambda d: d["summary"].pop("installed"), "one entry per arm"),
                (lambda d: d["summary"]["without"].update(load_rate="n/a"), "summary of arm without")):
            with self.subTest(message=message):
                doc = json.loads(json.dumps(good))
                change(doc)
                bad = self.tmp / "bad.json"
                bad.write_text(json.dumps(doc))
                code, _, err = self.run_main("report", str(bad))
                self.assertEqual(code, 2)
                self.assertIn(message, err)


if __name__ == "__main__":
    unittest.main()
