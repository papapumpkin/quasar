"""Tests for the fast judge's variants (questions per request, per-question states,
temperature) and the experiment runner's judge and claude arms.
Run: python3 -m unittest discover -s tests -k judge_variants"""

import copy
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from fake_judge_server import FakeJudge, choice, judge_env, noul  # noqa: E402

import experiment  # noqa: E402
import judge  # noqa: E402
import quasar  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "judge_variants"
FAKE_CLAUDE = Path(__file__).resolve().parent / "fake_claude.py"
# Golden request bodies and records, captured from judge.py before the variants existed.
GOLDEN = json.loads((FIXTURES / "golden.json").read_text())
CASE = json.loads((FIXTURES / "case.json").read_text())
DATA = CASE["data"]
NOTES = GOLDEN["scenarios"][0]["notes"]
NEW_FIELDS = ("variant", "requests", "gate")
SECTIONS = {"proof": "## Proof", "diff": "## Diff", "report": judge.REPORT_HEADING}
SPEC_HEADINGS = ("## Goal", "## Done when", "## Out of scope", "## Facts")


def config_for(url, **values):
    return judge.JudgeConfig(url=url, model="nimble", api_key=None, timeout=5.0, accept=0.3, reject=0.05,
                             max_chars=values.pop("max_chars", 18000), source="env", **values)


def run_phase(fake, notes=NOTES, lands=True, **values):
    """judge_phase on the fixture case against `fake`; returns (record, request bodies)."""
    config = config_for(fake.url, **values)
    fake.requests.clear()
    record = judge.judge_phase(config, {**DATA["phase_file"], "lands": lands}, DATA["spec"], DATA["facts"],
                               DATA["proof"], DATA["diff"], notes, DATA["sha"])
    return record, [r["body"] for r in fake.requests]


def golden_fake(**kw):
    return FakeJudge(answers=GOLDEN["answers"], usage=True, input_tokens=GOLDEN["input_tokens"], **kw)


def sections_in(state):
    return {name for name, heading in SECTIONS.items() if f"\n{heading}" in "\n" + state}


def request_chars(body):
    questions = [judge.Question(qid, q["type"], q["instructions"], q.get("criteria"))
                 for qid, q in body["questions"].items()]
    return len(body["state"]) + judge.question_chars(questions)


class JudgeVariantsDefaultTests(unittest.TestCase):
    def test_judge_variants_defaults_match_the_golden_requests_and_records(self):
        with golden_fake() as fake:
            for scenario in GOLDEN["scenarios"]:
                with self.subTest(scenario["name"]):
                    record, bodies = run_phase(fake, notes=scenario["notes"], lands=scenario["lands"],
                                               max_chars=scenario["max_chars"])
                    self.assertEqual(bodies, scenario["requests"])
                    self.assertEqual(record["variant"], {"questions_per_call": 0, "state_mode": "shared",
                                                         "temperature": 1.0})
                    self.assertEqual(record["requests"], 1)
                    for key in ("at", "latency_ms", *NEW_FIELDS):
                        record.pop(key)
                    self.assertEqual(record, scenario["record"])

    def test_judge_variants_config_without_new_keys_takes_the_defaults(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / judge.CONFIG_FILE).write_text('{"url": "http://127.0.0.1:9"}')
            config = judge.load_config(Path(home), judge_env())
        self.assertEqual((config.questions_per_call, config.state_mode, config.temperature),
                         (judge.DEFAULT_QUESTIONS_PER_CALL, judge.DEFAULT_STATE_MODE,
                          judge.DEFAULT_TEMPERATURE))
        self.assertEqual((judge.DEFAULT_QUESTIONS_PER_CALL, judge.DEFAULT_STATE_MODE,
                          judge.DEFAULT_TEMPERATURE), (0, "shared", 1.0))


class JudgeVariantsConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def load(self, data=None, **env):
        if data is not None:
            (self.home / judge.CONFIG_FILE).write_text(json.dumps(data))
        return judge.load_config(self.home, judge_env(**env))

    def test_judge_variants_keys_from_the_file_and_the_environment(self):
        config = self.load({"questions_per_call": 3, "state_mode": "per_question", "temperature": 2})
        self.assertEqual((config.questions_per_call, config.state_mode, config.temperature),
                         (3, "per_question", 2.0))
        config = self.load(QUASAR_JUDGE_QUESTIONS_PER_CALL="2", QUASAR_JUDGE_STATE_MODE="shared",
                           QUASAR_JUDGE_TEMPERATURE="0.5")
        self.assertEqual((config.questions_per_call, config.state_mode, config.temperature),
                         (2, "shared", 0.5))

    def test_judge_variants_bad_values_are_refused(self):
        for data, env, message in (
                ({"state_mode": "per-question"}, {}, "must be one of shared, per_question"),
                ({}, {"QUASAR_JUDGE_STATE_MODE": "each"}, "QUASAR_JUDGE_STATE_MODE must be one of"),
                ({"questions_per_call": -1}, {}, "must be 0 or more"),
                ({"questions_per_call": 1.5}, {}, "must be an integer"),
                ({}, {"QUASAR_JUDGE_QUESTIONS_PER_CALL": "two"}, "must be an integer"),
                ({"temperature": 0}, {}, "must be greater than 0"),
                ({}, {"QUASAR_JUDGE_TEMPERATURE": "-1"}, "must be greater than 0")):
            with self.subTest(data=data, env=env):
                with self.assertRaisesRegex(ValueError, message):
                    self.load(data, **env)

    def test_judge_variants_with_options_checks_each_option(self):
        config = config_for("http://127.0.0.1:9")
        changed = judge.with_options(config, {"model": "other", "temperature": 2}, "arm")
        self.assertEqual((changed.model, changed.temperature, changed.url), ("other", 2.0, config.url))
        for options in ({"state_mode": "x"}, {"temperature": 0}, {"colour": "red"}):
            with self.subTest(options):
                with self.assertRaises(ValueError):
                    judge.with_options(config, options, "arm")


class JudgeVariantsRequestTests(unittest.TestCase):
    def test_judge_variants_questions_per_call_and_the_verdict_alone(self):
        default = GOLDEN["scenarios"][0]["requests"][0]
        ids = list(default["questions"])
        with golden_fake() as fake:
            for n in (1, 2, 3, 5, 50):
                with self.subTest(n=n):
                    record, bodies = run_phase(fake, questions_per_call=n)
                    rest = len(ids) - 1
                    self.assertEqual(len(bodies), math.ceil(rest / n) + 1)
                    self.assertEqual(record["requests"], len(bodies))
                    self.assertEqual(list(bodies[-1]["questions"]), ["verdict"])
                    self.assertTrue(all(len(b["questions"]) <= n for b in bodies[:-1]))
                    self.assertEqual([q for b in bodies for q in b["questions"]],
                                     [q for q in ids if q != "verdict"] + ["verdict"])
                    # the shared state is the default one, untrimmed at 18000
                    self.assertTrue(all(b["state"] == default["state"] for b in bodies))
                    self.assertEqual(record["verdict"], default_record()["verdict"])
                    self.assertEqual(record["answers"], default_record()["answers"])

    def test_judge_variants_per_question_states_hold_only_their_evidence(self):
        want = {"claims_backed": {"proof", "diff", "report"},
                "proof_shows_goal": {"proof"}, "proof_clean": {"proof"}, "tests_run_in_proof": {"proof"},
                "tests_added": {"diff"}, "in_scope": {"diff"}, "no_scratch": {"diff"},
                "docs_match": {"diff"}}
        with golden_fake() as fake:
            for max_chars in (18000, 6000, 3500):
                for n in (0, 2):
                    with self.subTest(max_chars=max_chars, n=n):
                        record, bodies = run_phase(fake, state_mode="per_question", questions_per_call=n,
                                                   max_chars=max_chars)
                        self.assertIsNone(record["error"])
                        self.assertEqual(record["requests"], len(bodies))
                        seen = []
                        for body in bodies:
                            state = body["state"]
                            self.assertLessEqual(request_chars(body), max_chars)
                            self.assertTrue(all(h in state for h in SPEC_HEADINGS))
                            groups = {frozenset(want.get(qid, {"proof", "diff"})) for qid in body["questions"]}
                            self.assertEqual(len(groups), 1, list(body["questions"]))
                            self.assertEqual(sections_in(state), set(next(iter(groups))))
                            if n:
                                self.assertLessEqual(len(body["questions"]), n)
                            seen += list(body["questions"])
                        self.assertEqual(sorted(seen), sorted(GOLDEN["scenarios"][0]["requests"][0]["questions"]))
                        if n:
                            self.assertEqual(list(bodies[-1]["questions"]), ["verdict"])
                        else:
                            self.assertEqual(len(bodies), 4)
                            self.assertIn("done_evidence", [b for b in bodies if "verdict" in b["questions"]][0]["questions"])
                        if max_chars == 3500:
                            self.assertTrue(record["trimmed"])
        report = [b for b in bodies if "claims_backed" in b["questions"]][0]["state"]
        self.assertIn(NOTES, report)
        self.assertTrue(all(NOTES not in b["state"] for b in bodies if "claims_backed" not in b["questions"]))

    def test_judge_variants_a_state_without_a_receipt_drops_its_heading(self):
        args = (DATA["spec"], DATA["facts"], DATA["proof"], DATA["diff"], NOTES, DATA["sha"], 18000)
        whole, _ = judge.build_state(*args)
        for receipts in (("proof",), ("diff",), ("proof", "diff")):
            with self.subTest(receipts):
                state, trimmed = judge.build_state(*args, receipts)
                self.assertFalse(trimmed)
                self.assertEqual(sections_in(state), set(receipts))
                self.assertTrue(state.startswith(whole[:whole.index("## Proof")]))
                self.assertNotIn("\n\n\n", state)
        self.assertEqual(judge.build_state(*args, judge.RECEIPTS), (whole, False))


def default_record():
    return GOLDEN["scenarios"][0]["record"]


class JudgeVariantsTemperatureTests(unittest.TestCase):
    def test_judge_variants_scaling_nouls_and_choices(self):
        self.assertEqual(judge.scale_noul(0.04, 1.0), 0.04)
        self.assertEqual(judge.scale_noul(0.0, 1.0), 0.0)
        self.assertAlmostEqual(judge.scale_noul(0.5, 3.0), 0.5)
        logit = math.log(0.9 / 0.1)
        self.assertAlmostEqual(judge.scale_noul(0.9, 2.0), 1 / (1 + math.exp(-logit / 2)))
        self.assertAlmostEqual(judge.scale_noul(1.0, 2.0), 1 / (1 + math.exp(-math.log((1 - 1e-6) / 1e-6) / 2)))
        verdict = {"accept": 0.62, "redo": 0.3, "stop": 0.08}
        self.assertEqual(judge.scale_choice(verdict, 1.0), verdict)
        scaled = judge.scale_choice(verdict, 2.0)
        roots = {o: math.sqrt(p) for o, p in verdict.items()}
        for o in verdict:
            self.assertAlmostEqual(scaled[o], roots[o] / sum(roots.values()))
        self.assertAlmostEqual(sum(scaled.values()), 1.0)
        sharp = judge.scale_choice({"accept": 0.0, "redo": 1.0, "stop": 0.5}, 0.5)
        self.assertAlmostEqual(sum(sharp.values()), 1.0)
        self.assertGreater(sharp["accept"], 0)

    def test_judge_variants_temperature_applies_before_the_decision(self):
        with golden_fake() as fake:
            record, _ = run_phase(fake, temperature=2.0)
        old = default_record()
        self.assertEqual(old["decision"], "fail")
        self.assertEqual(old["vetoed_by"], ["done_2"])
        self.assertAlmostEqual(record["answers"]["done_2"], judge.scale_noul(0.04, 2.0))
        self.assertGreater(record["answers"]["done_2"], 0.05)
        self.assertEqual(record["vetoed_by"], [])
        self.assertEqual(record["decision"], "pass")
        self.assertEqual(record["verdict"], judge.scale_choice(old["verdict"], 2.0))
        self.assertEqual(record["variant"]["temperature"], 2.0)


class JudgeVariantsRecordTests(unittest.TestCase):
    def test_judge_variants_totals_over_requests(self):
        with golden_fake() as fake:
            record, bodies = run_phase(fake, questions_per_call=4, state_mode="per_question")
            self.assertEqual(record["variant"], {"questions_per_call": 4, "state_mode": "per_question",
                                                 "temperature": 1.0})
            self.assertEqual(record["input_tokens"], GOLDEN["input_tokens"] * len(bodies))
            self.assertEqual(record["requests"], len(bodies))
            self.assertIsInstance(record["latency_ms"], int)
            fake.usage = False
            record, _ = run_phase(fake, questions_per_call=4)
            self.assertIsNone(record["input_tokens"])
        with golden_fake() as fake:
            record, _ = run_phase(fake, questions_per_call=4, state_mode="per_question", max_chars=3500)
            self.assertTrue(record["trimmed"])

    def test_judge_variants_an_error_in_any_request_makes_an_error_record(self):
        with golden_fake(missing=("verdict",)) as fake:
            record, bodies = run_phase(fake, questions_per_call=3)
        self.assertIn("no answer to 'verdict'", record["error"])
        self.assertEqual(record["requests"], len(bodies))
        self.assertEqual((record["verdict"], record["answers"], record["decision"], record["input_tokens"]),
                         ({}, {}, "unsure", None))
        with golden_fake(missing=("proof_clean",)) as fake:
            record, bodies = run_phase(fake, questions_per_call=3)
        self.assertEqual((record["requests"], len(bodies)), (1, 1))
        self.assertIsNotNone(record["error"])

    def test_judge_variants_old_and_new_records_still_read(self):
        old = {**default_record(), "at": "2026-12-01T00:00:00+00:00", "latency_ms": 24600}
        with golden_fake() as fake:
            new, _ = run_phase(fake, questions_per_call=2)
        review = {"kind": "review", "sha": DATA["sha"], "at": "2026-12-01T00:01:00+00:00", "verdict": "pass"}
        for record in (old, new):
            with self.subTest(new="variant" in record):
                self.assertTrue(judge.readable_record(record))
                self.assertTrue(quasar._judgement_readable(record))
                self.assertTrue(judge.readable_record(json.loads(json.dumps(record))))
        data = judge.report_data([("n", "p", [old, review, new, dict(review)], None)])
        self.assertEqual(data["counts"]["judged"], 2)


class JudgeVariantsJudgeCaseTests(unittest.TestCase):
    def test_judge_variants_judge_case_is_judge_phase_on_case_data(self):
        with golden_fake() as fake:
            config = config_for(fake.url)
            from_case = judge.judge_case(config, DATA)
            from_phase = judge.judge_phase(config, DATA["phase_file"], DATA["spec"], DATA["facts"],
                                           DATA["proof"], DATA["diff"], None, DATA["sha"])
            self.assertEqual(fake.requests[0]["body"], fake.requests[1]["body"])
        for record in (from_case, from_phase):
            record.pop("at"), record.pop("latency_ms")
        self.assertEqual(from_case, from_phase)


class JudgeVariantsArmTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.log = self.tmp / "claude.log"
        env = {**judge_env(), "QUASAR_HOME": str(self.tmp / "home"), "QUASAR_SKILLEVAL_CLAUDE": str(FAKE_CLAUDE),
               "FAKE_CLAUDE_LOG": str(self.log)}
        env.pop("FAKE_CLAUDE_MODE", None)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def case(self):
        self.assertIsNone(experiment.case_problem(CASE))
        return copy.deepcopy(CASE)

    def test_judge_variants_judge_arm_on_the_fixture_case(self):
        self.assertIn("judge", experiment.ARMS)
        with golden_fake() as fake:
            os.environ["QUASAR_JUDGE_URL"] = fake.url
            result = experiment.ARMS["judge"]({"questions_per_call": 2, "temperature": 1.5}, self.case())
            self.assertEqual(set(result), set(experiment.RESULT_KEYS))
            self.assertIsNone(result["error"])
            self.assertEqual(result["cost_usd"], 0)
            self.assertEqual(set(result["output"]), {"p_accept", "answers"})
            self.assertNotIn("verdict", result["output"]["answers"])
            verdict = judge.scale_choice({"accept": 0.62, "redo": 0.3, "stop": 0.08}, 1.5)
            self.assertAlmostEqual(result["output"]["p_accept"], verdict["accept"])
            self.assertEqual(result["input_tokens"], GOLDEN["input_tokens"] * len(fake.requests))
            self.assertEqual(list(fake.requests[-1]["body"]["questions"]), ["verdict"])
            self.assertTrue(all(r["body"]["model"] == "nimble" for r in fake.requests))
            result = experiment.ARMS["judge"]({"model": "nimble-2"}, self.case())
            self.assertEqual(fake.requests[-1]["body"]["model"], "nimble-2")
            self.assertIsNone(result["error"])
            fake.status, fake.detail = 503, "loading"
            result = experiment.ARMS["judge"]({}, self.case())
            self.assertIn("HTTP 503", result["error"])
            self.assertIsNone(result["output"])
        for options, message in (({"accept": 0.5}, "unknown options accept"),
                                 ({"state_mode": "each"}, "invalid judge config")):
            with self.subTest(options):
                self.assertIn(message, experiment.ARMS["judge"](options, self.case())["error"])
        del os.environ["QUASAR_JUDGE_URL"]
        self.assertIn("not configured", experiment.ARMS["judge"]({}, self.case())["error"])

    def test_judge_variants_claude_arm_on_the_fixture_case(self):
        self.assertIn("claude", experiment.ARMS)
        result = experiment.ARMS["claude"]({}, self.case())
        self.assertEqual(set(result), set(experiment.RESULT_KEYS))
        self.assertIsNone(result["error"])
        self.assertEqual(result["cost_usd"], 0.0125)
        self.assertIsNone(result["input_tokens"])
        self.assertIsInstance(result["latency_ms"], int)
        questions = judge.questions_for(DATA["phase_file"], DATA["facts"])
        nouls = [q.id for q in questions if q.type == "noul"]
        self.assertEqual(list(result["output"]["answers"]), nouls)
        self.assertEqual(result["output"]["answers"][nouls[0]], 1.0)   # 1.2, clamped
        self.assertTrue(all(result["output"]["answers"][q] == 0.8 for q in nouls[1:]))
        self.assertAlmostEqual(result["output"]["p_accept"], 0.5)      # 0.6 of 1.2
        call = json.loads(self.log.read_text().splitlines()[-1])
        self.assertEqual(call["argv"][call["argv"].index("--model") + 1], "haiku")
        self.assertTrue(call["cwd_is_temp"] and not call["cwd_in_git"])
        state, _ = experiment.claude_request(DATA)
        self.assertIn(state.rstrip(), call["stdin"])
        with golden_fake() as fake:   # the state the default judge sends for the same case
            judge.judge_case(config_for(fake.url), DATA)
            self.assertEqual(fake.requests[0]["body"]["state"], state)
        for q in questions:
            self.assertIn(f"`{q.id}`", call["stdin"])
            self.assertIn(q.criteria["true" if q.type == "noul" else "accept"], call["stdin"])
        schema = json.loads(call["argv"][call["argv"].index("--json-schema") + 1])
        self.assertEqual(schema["required"], [q.id for q in questions])
        experiment.ARMS["claude"]({"model": "sonnet"}, self.case())
        call = json.loads(self.log.read_text().splitlines()[-1])
        self.assertEqual(call["argv"][call["argv"].index("--model") + 1], "sonnet")

    def test_judge_variants_claude_arm_errors(self):
        for mode, message, cost in (("bad_verdict", "malformed reply: the verdict is not an object", 0.0125),
                                    ("exit", "exited 3", None),
                                    ("no_structured", "no structured_output", None)):
            with self.subTest(mode):
                os.environ["FAKE_CLAUDE_MODE"] = mode
                result = experiment.ARMS["claude"]({}, self.case())
                self.assertIn(message, result["error"])
                self.assertIsNone(result["output"])
                self.assertEqual(result["cost_usd"], cost)
        del os.environ["FAKE_CLAUDE_MODE"]
        self.assertIn("unknown options", experiment.ARMS["claude"]({"temperature": 2}, self.case())["error"])
        questions = judge.questions_for(DATA["phase_file"], DATA["facts"])
        reply = {q.id: 0.5 for q in questions if q.type == "noul"}
        with self.assertRaisesRegex(ValueError, "every verdict probability is 0"):
            experiment.claude_output({**reply, "verdict": {"accept": 0, "redo": 0, "stop": 0}}, questions)
        with self.assertRaisesRegex(ValueError, "no answer to 'in_scope'"):
            experiment.claude_output({k: v for k, v in reply.items() if k != "in_scope"}, questions)


VARIANTS = [("shared, all in one (default)", {}),
            ("shared, 4 per request", {"questions_per_call": 4}),
            ("shared, 2 per request", {"questions_per_call": 2}),
            ("per_question", {"state_mode": "per_question"}),
            ("per_question, 4 per request", {"state_mode": "per_question", "questions_per_call": 4}),
            ("per_question, 2 per request", {"state_mode": "per_question", "questions_per_call": 2})]


class JudgeVariantsDemoTests(unittest.TestCase):
    def test_judge_variants_demo_requests(self):
        lines = [f"\nfixture phase {DATA['phase']}: {len(judge.questions_for(DATA['phase_file'], DATA['facts']))} "
                 f"questions, max_chars 18000; characters per request are state plus question text"]
        with golden_fake() as fake:
            for name, values in VARIANTS:
                record, bodies = run_phase(fake, **values)
                self.assertIsNone(record["error"])
                chars = [request_chars(b) for b in bodies]
                self.assertTrue(all(c <= 18000 for c in chars))
                lines.append(f"{name}: {record['requests']} request{'s' * (record['requests'] != 1)}, "
                             f"{sum(chars)} characters in all")
                for body, n in zip(bodies, chars):
                    shown = "+".join(sorted(sections_in(body["state"]), key=list(SECTIONS).index))
                    lines.append(f"  {n:>6} chars, {len(body['questions']):>2} question{'s' * (len(body['questions']) != 1)}, state {shown}")
        self.assertLess(len(lines), 60)
        print("\n".join(lines))


if __name__ == "__main__":
    unittest.main()
