"""Tests for the fast judge's escalate-when-unsure gate: its config keys, the `gate`
field of every judge record, `quasar judge-gate`, `review --by-judge`, and how
judge-report, findings, signals and the page treat the gate's approvals.
Run: python3 -m unittest discover -s tests -k judge_gate"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from fake_judge_server import FakeJudge, choice, judge_env, noul  # noqa: E402
from test_quasar import Fixture, phase  # noqa: E402

import dream_signals  # noqa: E402
import judge  # noqa: E402
import quasar  # noqa: E402

GATE_VARS = ("QUASAR_JUDGE_GATE", "QUASAR_JUDGE_GATE_ACCEPT", "QUASAR_JUDGE_GATE_SAMPLE")
REVIEW_KEYS = ["kind", "sha", "at", "verdict"]
# The keys of a judge record before this phase; the gate adds only "gate".
JUDGE_KEYS = ["kind", "sha", "at", "model", "decision", "verdict_decision", "vetoed_by", "verdict",
              "answers", "facts", "trimmed", "input_tokens", "latency_ms", "error", "variant", "requests"]
LOW_SHA = "00000000" + "a" * 32    # int(sha[:8], 16) / 16**8 == 0: sampled at any share above 0
HIGH_SHA = "ffffffff" + "a" * 32   # just under 1: sampled only at share 1
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "judge_variants"


def config(**values):
    base = {"url": "http://127.0.0.1:9", "model": "nimble", "api_key": None, "timeout": 5.0,
            "accept": 0.3, "reject": 0.05, "max_chars": 18000, "source": "env"}
    return judge.JudgeConfig(**{**base, **values})


def record(sha=HIGH_SHA, accept=0.95, vetoed_by=(), error=None):
    if error is not None:
        return {"sha": sha, "error": error, "vetoed_by": [], "verdict": {}}
    return {"sha": sha, "error": None, "vetoed_by": list(vetoed_by),
            "verdict": {"accept": accept, "redo": 1 - accept, "stop": 0.0}}


class JudgeGateConfigTests(unittest.TestCase):
    def load(self, file=None, **env):
        with tempfile.TemporaryDirectory() as home:
            if file is not None:
                (Path(home) / judge.CONFIG_FILE).write_text(json.dumps(file))
            return judge.load_config(Path(home), judge_env(**env))

    def test_judge_gate_keys_and_defaults(self):
        self.assertEqual((judge.DEFAULT_GATE, judge.DEFAULT_GATE_ACCEPT, judge.DEFAULT_GATE_SAMPLE),
                         (False, 0.9, 0.2))
        self.assertEqual([judge.KEYS[k][0] for k in ("gate", "gate_accept", "gate_sample")], list(GATE_VARS))
        c = self.load({})
        self.assertEqual((c.gate, c.gate_accept, c.gate_sample),
                         (judge.DEFAULT_GATE, judge.DEFAULT_GATE_ACCEPT, judge.DEFAULT_GATE_SAMPLE))

    def test_judge_gate_set_in_the_file_or_the_environment(self):
        c = self.load({"gate": True, "gate_accept": 1, "gate_sample": 0})
        self.assertEqual((c.gate, c.gate_accept, c.gate_sample), (True, 1.0, 0.0))
        for raw, want in (("1", True), ("true", True), ("on", True), ("0", False), ("false", False)):
            with self.subTest(raw):
                self.assertIs(self.load({"gate": not want}, QUASAR_JUDGE_GATE=raw).gate, want)
        c = self.load(QUASAR_JUDGE_URL="http://127.0.0.1:9", QUASAR_JUDGE_GATE_ACCEPT="0.75",
                      QUASAR_JUDGE_GATE_SAMPLE="0.5")
        self.assertEqual((c.gate, c.gate_accept, c.gate_sample), (False, 0.75, 0.5))

    def test_judge_gate_invalid_values_are_refused(self):
        bad_files = [{"gate": "yes"}, {"gate": 1}, {"gate_accept": 0}, {"gate_accept": 1.5},
                     {"gate_sample": -0.1}, {"gate_sample": 1.01}, {"gate_accept": "high"}]
        for data in bad_files:
            with self.subTest(data), self.assertRaises(ValueError):
                self.load(data)
        with self.assertRaisesRegex(ValueError, "QUASAR_JUDGE_GATE must be true or false"):
            self.load({}, QUASAR_JUDGE_GATE="maybe")


class JudgeGateValueTests(unittest.TestCase):
    def test_judge_gate_off_whatever_the_judge_says(self):
        for r in (record(), record(accept=0.1), record(error="down")):
            self.assertEqual(judge.gate_value(r, config()), "off")

    def test_judge_gate_pass_needs_the_threshold_and_no_veto(self):
        on = config(gate=True, gate_sample=0.0)
        self.assertEqual(judge.gate_value(record(accept=0.9), on), "pass")
        self.assertEqual(judge.gate_value(record(accept=0.8999), on), "review")
        self.assertEqual(judge.gate_value(record(accept=0.99, vetoed_by=["in_scope"]), on), "review")
        self.assertEqual(judge.gate_value(record(error="connection refused"), on), "review")
        self.assertEqual(judge.gate_value(record(accept=0.7), config(gate=True, gate_accept=0.7,
                                                                     gate_sample=0.0)), "pass")

    def test_judge_gate_sampling_is_fixed_by_the_sha(self):
        on = config(gate=True, gate_sample=0.2)
        self.assertEqual(judge.gate_value(record(sha=LOW_SHA), on), "sampled")
        self.assertEqual(judge.gate_value(record(sha=HIGH_SHA), on), "pass")
        self.assertEqual(judge.gate_value(record(sha=LOW_SHA, accept=0.5), on), "review")
        self.assertEqual(judge.gate_value(record(sha=HIGH_SHA), config(gate=True, gate_sample=1.0)), "sampled")
        self.assertEqual(judge.gate_value(record(sha=LOW_SHA), config(gate=True, gate_sample=0.0)), "pass")
        for sha in ("33333333" + "0" * 32, "34000000" + "0" * 32):
            want = int(sha[:8], 16) / 16**8 < 0.2
            self.assertEqual(judge.sampled(sha, 0.2), want)
        self.assertTrue(judge.sampled("33333332" + "0" * 32, 0.2))
        self.assertFalse(judge.sampled("33333334" + "0" * 32, 0.2))

    def test_judge_gate_reads_p_accept_after_temperature(self):
        answers = {"verdict": choice({"accept": 0.92, "redo": 0.06, "stop": 0.02})}
        case = json.loads((FIXTURES / "case.json").read_text())["data"]
        with FakeJudge(answers=answers, defaults={"noul": noul(0.9)}) as fake:
            for temperature, gate in ((1.0, "pass"), (3.0, "review")):
                c = config(url=fake.url, gate=True, gate_sample=0.0, temperature=temperature)
                r = judge.judge_case(c, {**case, "sha": HIGH_SHA})
                self.assertEqual(r["gate"], gate, r["verdict"])
                self.assertEqual(r["gate"] == "pass", r["verdict"]["accept"] >= c.gate_accept)

    def test_judge_gate_line_is_printed_last(self):
        r = {"sha": HIGH_SHA, "error": None, "decision": "pass", "answers": {"in_scope": 0.9},
             "verdict": {"accept": 0.95, "redo": 0.04, "stop": 0.01}, "gate": "sampled"}
        self.assertEqual(judge.result_lines(r, "a")[-1], "gate: sampled")
        self.assertEqual(judge.result_lines({**r, "error": "down", "gate": "review"}, "a"),
                         ["judge: unavailable: down", "gate: review"])


class JudgeGateReportDataTests(unittest.TestCase):
    def judged(self, sha, gate):
        return {"kind": "judge", "sha": sha, "error": None, "input_tokens": 10, "latency_ms": 5,
                "decision": "pass", "verdict_decision": "pass", "verdict": {"accept": 0.95},
                "answers": {"in_scope": 0.9}, "vetoed_by": [], "gate": gate}

    def test_judge_gate_approvals_are_not_paired_as_reviews(self):
        records = [self.judged("s1", "pass"), {"kind": "review", "sha": "s1", "verdict": "pass", "by": "judge"}]
        self.assertEqual(judge.pair_reviews(records), [])
        data = judge.report_data([("n", "a", records, None),
                                  ("n", "b", [self.judged("s2", "sampled"),
                                              {"kind": "review", "sha": "s2", "verdict": "fail"}], None)])
        self.assertEqual(data["counts"]["reviews"], 1)
        self.assertEqual(data["gate"], {"approved_phases": 1, "sampled_reviews": 1, "sampled_reviewer_passed": 0})
        self.assertIn("7. Gate: 1 phase approved by the fast judge without the reviewer; reviewer passed "
                      "0 of 1 sampled gate passes", judge.report_lines(data))

    def test_judge_gate_section_absent_while_the_gate_did_nothing(self):
        records = [self.judged("s1", "off"), {"kind": "review", "sha": "s1", "verdict": "pass"}]
        lines = judge.report_lines(judge.report_data([("n", "a", records, None)]))
        self.assertFalse(any(line.startswith("7. Gate") for line in lines))

    def test_judge_gate_readable_records(self):
        self.assertTrue(judge.readable_record({"kind": "review", "sha": "s", "verdict": "pass", "by": "judge"}))
        self.assertFalse(judge.readable_record({"kind": "review", "sha": "s", "verdict": "pass", "by": "me"}))
        self.assertTrue(judge.readable_record(self.judged("s", "sampled")))
        self.assertFalse(judge.readable_record(self.judged("s", "maybe")))


class JudgeGateCliTests(Fixture):
    """The gate through quasar.py, with a fake judge and a clean judge environment."""

    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("QUASAR_JUDGE_")}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        self.neb = self.write_nebula([phase("a"), phase("b")])
        self.shas, self.worktrees = {}, {}
        for pid in ("a", "b"):
            self.worktrees[pid] = self.start(pid)["worktree"]
            self.shas[pid] = self.commit_in(self.worktrees[pid], f"{pid}.txt")
            code, out = self.run_cli("check", "demo", pid)
            self.assertEqual(code, 0, out)
        self.fake = FakeJudge(answers={"verdict": choice({"accept": 0.95, "redo": 0.04, "stop": 0.01})},
                              defaults={"noul": noul(0.9)}).start()
        self.addCleanup(self.fake.stop)
        os.environ["QUASAR_JUDGE_URL"] = self.fake.url

    def gate(self, on=True, sample=0.0):
        os.environ.update({"QUASAR_JUDGE_GATE": "1" if on else "0", "QUASAR_JUDGE_GATE_SAMPLE": str(sample)})

    def records(self, pid="a"):
        path = self.neb / "judgements" / f"{pid}.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def ledger(self):
        path = self.neb / "ledger.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def state(self, pid="a"):
        return self.phase_state(self.neb, pid)

    def judge_cli(self, pid="a"):
        code, out = self.run_cli("judge", "demo", pid, self.shas[pid])
        self.assertEqual(code, 0, out)
        return out

    def by_judge(self, pid="a", *extra):
        return self.run_cli("review", "demo", pid, self.shas[pid], "pass", *extra, "--by-judge")

    def test_judge_gate_command_reads_only_the_config(self):
        self.assertEqual(self.run_cli("judge-gate"), (0, "gate: off\n"))
        self.gate()
        self.assertEqual(self.run_cli("judge-gate"), (0, "gate: on\n"))
        os.environ["QUASAR_JUDGE_GATE_ACCEPT"] = "2"
        self.assertEqual(self.run_cli("judge-gate"), (0, "gate: off\n"))
        del os.environ["QUASAR_JUDGE_GATE_ACCEPT"]
        del os.environ["QUASAR_JUDGE_URL"]
        self.assertEqual(self.run_cli("judge-gate"), (0, "gate: off\n"))
        self.assertEqual(self.fake.requests, [])

    def test_judge_gate_off_records_as_before(self):
        out = self.judge_cli()
        self.assertEqual(out.splitlines()[-1], "gate: off")
        self.assertEqual(out.splitlines()[0], f"judge: pass p(accept)=0.95 a {self.shas['a'][:10]}")
        code, out = self.run_cli("review", "demo", "a", self.shas["a"], "pass")
        self.assertEqual((code, out), (0, f"ok: a approved at {self.shas['a'][:10]}\n"))
        judged, reviewed = self.records()
        self.assertEqual(list(judged), JUDGE_KEYS + ["gate"])
        self.assertEqual(judged["gate"], "off")
        self.assertEqual(list(reviewed), REVIEW_KEYS)
        event = [e for e in self.ledger() if e["event"] == "review"][-1]
        self.assertNotIn("by", event)

    def test_judge_gate_pass_approves_without_a_reviewer(self):
        self.gate()
        self.assertEqual(self.judge_cli().splitlines()[-1], "gate: pass")
        code, out = self.by_judge()
        self.assertEqual((code, out), (0, f"ok: a approved at {self.shas['a'][:10]} by the fast judge\n"))
        st = self.state()
        self.assertEqual(st["approved_sha"], self.shas["a"])
        self.assertIs(st["review_stale"], False)
        text = (self.neb / "reviews" / "a.md").read_text()
        self.assertTrue(text.startswith(f"Approved by the fast judge at {self.shas['a']}\n"), text)
        for part in ("`fake-nimble`", "p(accept) 0.95", "threshold 0.9"):
            self.assertIn(part, text)
        self.assertFalse((self.neb / "reviews" / "a").exists())
        review = self.records()[-1]
        self.assertEqual({k: review[k] for k in ("kind", "verdict", "by")},
                         {"kind": "review", "verdict": "pass", "by": "judge"})
        event = [e for e in self.ledger() if e["event"] == "review"][-1]
        self.assertEqual((event["verdict"], event["round"], event["by"]), ("pass", None, "judge"))
        code, out = self.run_cli("land", "demo", "a", self.shas["a"])
        self.assertEqual(code, 0, out)

    def test_judge_gate_by_judge_refusals(self):
        def refused(pattern, pid="a", *extra):
            code, out = self.by_judge(pid, *extra)
            self.assertEqual(code, 1, out)
            self.assertRegex(out, pattern)
            self.assertNotIn("approved_sha", self.state(pid))
        refused("gate is off")   # gate off, not judged
        self.judge_cli()         # gate: off record
        refused("gate is off")
        self.gate()
        refused("latest judgement .* is gate: off")
        self.gate(sample=1.0)
        self.assertEqual(self.judge_cli().splitlines()[-1], "gate: sampled")
        refused("gate: sampled, not pass")
        os.environ["QUASAR_JUDGE_GATE_ACCEPT"] = "0.99"
        self.assertEqual(self.judge_cli().splitlines()[-1], "gate: review")
        refused("gate: review, not pass")
        refused("not judged", "b")
        refused("records only a pass, with no --report", "a", "--report", "x.md")
        code, out = self.run_cli("review", "demo", "a", self.shas["a"], "fail", "--by-judge")
        self.assertEqual(code, 1, out)
        self.assertIn("records only a pass", out)
        self.assertEqual(self.state().get("failed_reviews", 0), 0)
        self.assertFalse(any(r.get("kind") == "review" for r in self.records()))

    def test_judge_gate_by_judge_needs_current_checks_and_proof(self):
        self.gate()
        self.judge_cli()
        (self.neb / "proofs" / "a.md").write_text("edited\n")
        code, out = self.by_judge()
        self.assertEqual(code, 1, out)
        self.assertIn("proof for a is missing, was edited", out)
        self.shas["a"] = self.commit_in(self.worktrees["a"], "more.txt")
        self.judge_cli()
        code, out = self.by_judge()
        self.assertEqual(code, 1, out)
        self.assertIn("run `check` first", out)

    def test_judge_gate_by_judge_rechecks_the_threshold(self):
        self.gate()
        self.judge_cli()
        os.environ["QUASAR_JUDGE_GATE_ACCEPT"] = "0.99"
        code, out = self.by_judge()
        self.assertEqual(code, 1, out)
        self.assertIn("below gate_accept 0.99", out)

    def test_judge_gate_approvals_are_not_review_rounds(self):
        self.gate()
        self.judge_cli()
        self.assertEqual(self.by_judge()[0], 0)
        code, out = self.run_cli("findings", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["rounds_total"], 0)
        a = next(p for p in dream_signals.gather(self.repo, ["demo"])["nebulas"][0]["phases"] if p["id"] == "a")
        self.assertEqual((a["rounds"], a["first_review_pass"], a["findings"]), (0, None, []))
        code, out = self.run_cli("judge-report", "demo", "--json")
        data = json.loads(out)
        self.assertEqual(data["counts"]["reviews"], 0)
        self.assertEqual(data["gate"]["approved_phases"], 1)

    def test_judge_gate_page_shows_the_judge_approval(self):
        self.gate()
        self.judge_cli()
        self.assertEqual(self.by_judge()[0], 0)
        sections = {s["id"]: s for s in quasar.nebula_page(quasar.Nebula("demo"))["sections"]}
        review = sections["phase-a-review"]["parts"]
        self.assertIn("**Approved by the fast judge** at", review[1])
        self.assertIn("No reviewer read this commit.", review[2])
        fast = sections["phase-a-judge"]["parts"]
        self.assertEqual(fast[0], "### Fast judge (gate: pass)")
        self.assertIn("approved by the fast judge, without a reviewer", fast[1]["summary"])

    def test_judge_gate_demo_trace(self):
        lines = ["$ quasar judge-gate  (QUASAR_JUDGE_GATE unset)", self.run_cli("judge-gate")[1].strip()]
        self.gate()
        lines += ["$ QUASAR_JUDGE_GATE=1 QUASAR_JUDGE_GATE_SAMPLE=0 quasar judge-gate",
                  self.run_cli("judge-gate")[1].strip()]
        out = self.judge_cli("a")
        r = self.records("a")[-1]
        lines += ["$ quasar judge demo a <sha a>  (fake judge: p(accept) 0.95, every p(yes) 0.9)",
                  out.splitlines()[0], "  ...", out.splitlines()[-1],
                  f"record: gate={r['gate']!r} p(accept)={r['verdict']['accept']} vetoed_by={r['vetoed_by']}"]
        code, out = self.by_judge("a")
        lines += ["$ quasar review demo a <sha a> pass --by-judge", f"exit {code}: {out.strip()}"]
        review = self.records("a")[-1]
        lines += [f"review record: by={review['by']!r} verdict={review['verdict']!r}",
                  f"approved_sha is sha a: {self.state('a')['approved_sha'] == self.shas['a']}",
                  "reviews/a.md: " + (self.neb / "reviews" / "a.md").read_text().splitlines()[0]
                  .replace(self.shas["a"], "<sha a>")]
        self.gate(sample=1.0)
        out = self.judge_cli("b")
        lines += ["$ QUASAR_JUDGE_GATE_SAMPLE=1 quasar judge demo b <sha b>", out.splitlines()[-1]]
        code, out = self.by_judge("b")
        lines += ["$ quasar review demo b <sha b> pass --by-judge",
                  f"exit {code}: {out.strip().replace(self.shas['b'][:10], '<sha b>')}"]
        code, out = self.run_cli("review", "demo", "b", self.shas["b"], "pass")
        lines += ["$ quasar review demo b <sha b> pass  (the reviewer passed the sampled sha)",
                  f"exit {code}"]
        code, out = self.run_cli("judge-report", "demo")
        lines += ["$ quasar judge-report demo  (gate section)"] + [l for l in out.splitlines() if "Gate" in l]
        print("\n" + "\n".join(lines))
        self.assertLess(len(lines), 40)
        self.assertIn("gate: pass", lines)
        self.assertIn("gate: sampled", lines)
        self.assertTrue(any("7. Gate: 1 phase approved" in l and "passed 1 of 1 sampled" in l for l in lines))


if __name__ == "__main__":
    unittest.main()
