"""Tests for `quasar.py signals` (scripts/quasar_core/dream_signals.py).

Run: python3 -m unittest -v tests/test_dream_signals.py (also picked up by discovery).
"""

import contextlib
import datetime
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_ledger import BrokenDir  # noqa: E402
from test_quasar import NEBULA_MD, Fixture, phase, sh  # noqa: E402

from quasar_core import dream_signals  # noqa: E402
from quasar_core import ledger  # noqa: E402
from quasar_core import lessons  # noqa: E402
from quasar_core import cli  # noqa: E402
from quasar_core import gitops  # noqa: E402

FAILED_ROUND = """\
Verdict: fail at {sha}

VERDICT: FAIL
Criteria:
- [FAIL] The parser reads an empty file:
  it raises on "". Catch: a test that parses ""
- [PASS] The parser is documented.
Proof: FAIL: the proof shows a traceback. Catch: judgment
Blocking issues:
- none
"""

BLOCKING_ROUND = """\
Verdict: fail at {sha}

Criteria:
- [PASS] everything
Proof: pass
Blocking issues:
- The error names no file,
  so nobody can find it. Catch: a lint rule
"""

PASSED_ROUND = "Verdict: pass at {sha}\n\nCriteria:\n- [PASS] it works\nProof: pass\nBlocking issues:\n- none\n"


class SignalsFixture(Fixture):
    def setUp(self):
        super().setUp()
        self._claude = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = str(Path(self.tmp.name) / "claude-config")
        self.report = Path(self.tmp.name) / "report.md"

    def tearDown(self):
        if self._claude is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = self._claude
        super().tearDown()

    def ok(self, *argv, code=0):
        got, out = self.run_cli(*argv)
        self.assertEqual(got, code, f"{argv}: {out}")
        return out

    def git(self, *args, env=None):
        return sh("git", *args, cwd=self.repo, env={**os.environ, **(env or {})})

    def signals(self, *names):
        return json.loads(self.ok("signals", *names, "--json"))

    def nebula(self, data, name="demo"):
        return next(n for n in data["nebulas"] if n["name"] == name)

    def phase_of(self, data, pid, name="demo"):
        return next(p for p in self.nebula(data, name)["phases"] if p["id"] == pid)

    def start(self, pid, name="demo"):
        return Path(json.loads(self.ok("start", name, pid))["worktree"])

    def land(self, pid, files, name="demo", verdicts=("pass",)):
        """Start the phase, commit each file, check, record the verdicts (with a report),
        and land. Returns the phase's commits."""
        wt = self.start(pid, name)
        shas = [self.commit_in(wt, f, f"{pid} {f}\n") for f in files]
        self.ok("check", name, pid)
        for verdict in verdicts:
            self.report.write_text(f"{verdict.upper()}\n- [{verdict.upper()}] it works\n")
            self.ok("review", name, pid, shas[-1], verdict, "--report", str(self.report))
        self.ok("land", name, pid, shas[-1])
        return shas

    def commit_main(self, filename, content, message, env=None):
        Path(self.repo, filename).write_text(content)
        self.git("add", filename)
        self.git("commit", "-qm", message, env=env)
        return self.git("rev-parse", "HEAD")


class PhaseTests(SignalsFixture):
    def test_clean_phases_rounds_and_first_review_pass(self):
        self.write_nebula([phase("a"), phase("b"), phase("c")])
        self.land("a", ["a.txt"])
        self.land("b", ["b.txt"], verdicts=("fail", "pass"))
        data = self.signals()
        a, b, c = (self.phase_of(data, p) for p in "abc")
        self.assertEqual((a["status"], a["clean"], a["rounds"], a["first_review_pass"]), ("passed", True, 1, True))
        self.assertEqual((b["status"], b["clean"], b["rounds"], b["first_review_pass"]), ("passed", False, 2, False))
        self.assertEqual(b["counts"], {"checks": 1, "failed_reviews": 1, "rebases": 0, "spec_defects": 0})
        self.assertEqual((c["status"], c["clean"], c["rounds"], c["first_review_pass"]), ("pending", False, 0, None))
        self.assertEqual(c["counts"], {"checks": 0, "failed_reviews": 0, "rebases": 0, "spec_defects": 0})
        self.assertEqual(data["repo"], "repo")
        totals = dict(data["totals"])
        self.assertIsNotNone(totals.pop("median_phase_seconds"))
        [version] = totals.pop("by_version")
        self.assertRegex(version.pop("config_hash"), r"^[0-9a-f]{12}$")
        self.assertEqual(version, {"version": ledger.plugin_version(), "rounds": 3, "passed": 2,
                                   "first_reviews": 2, "first_passed": 1, "skew": None})
        self.assertEqual(totals, {
            "nebulas": 1, "phases": 3, "clean": 1, "failed_reviews": 1, "spec_defects": 0,
            "human_comments": 0, "merged": 0, "reverted": 0, "phases_reviewed": 2, "first_review_passed": 1,
            "tokens": None, "phases_timed": 2})
        md = self.ok("signals").splitlines()
        self.assertEqual(md[0], "# Signals for repo")
        self.assertIn("## demo: Demo nebula", md)
        a_line, b_line, c_line = (next(x for x in md if x.startswith(f"- {p} ")) for p in "abc")
        self.assertRegex(a_line, r"^- a \(Phase a\): passed, clean, 1 review round, first review passed, "
                                 r"not merged, time \d+s, tokens unknown$")
        self.assertRegex(b_line, r"^- b \(Phase b\): passed, checks 1, failed reviews 1, 2 review rounds, "
                                 r"first review failed, not merged, time \d+s, tokens unknown$")
        self.assertEqual(c_line, "- c (Phase c): pending, no reviews, merge unknown, time unknown, tokens unknown")
        self.assertRegex(md[-1], r"^1 nebulas, 3 phases, 1 clean, 1 failed reviews, 0 spec defects, "
                                 r"0 human comments, 0 merged, 0 reverted; first review passed for 1 of 2 phases; "
                                 r"tokens unknown, median phase time \d+s over 2 phases$")

    def test_findings_from_round_files_and_the_single_round_fallback(self):
        d = self.write_nebula([phase("a"), phase("b"), phase("c")])
        rounds = d / "reviews" / "a"
        rounds.mkdir(parents=True)
        (rounds / "001.md").write_text(FAILED_ROUND.format(sha="1" * 40))
        (rounds / "002.md").write_text(BLOCKING_ROUND.format(sha="2" * 40))
        (rounds / "003.md").write_text(PASSED_ROUND.format(sha="3" * 40))
        (d / "reviews" / "a.md").write_text(PASSED_ROUND.format(sha="3" * 40))
        (d / "reviews" / "b.md").write_text(BLOCKING_ROUND.format(sha="4" * 40))
        data = self.signals("demo")
        a, b, c = (self.phase_of(data, p) for p in "abc")
        self.assertEqual(a["findings"], [
            {"round": 1, "text": '[FAIL] The parser reads an empty file: it raises on "". Catch: a test that parses ""',
             "file": str(rounds / "001.md")},
            {"round": 1, "text": "proof: the proof shows a traceback. Catch: judgment", "file": str(rounds / "001.md")},
            {"round": 2, "text": "blocking: The error names no file, so nobody can find it. Catch: a lint rule",
             "file": str(rounds / "002.md")},
        ])
        self.assertEqual((a["rounds"], a["first_review_pass"]), (3, False))
        self.assertEqual(b["findings"], [
            {"round": 1, "text": "blocking: The error names no file, so nobody can find it. Catch: a lint rule",
             "file": str(d / "reviews" / "b.md")}])
        self.assertEqual((b["rounds"], b["first_review_pass"]), (1, False))
        self.assertEqual((c["rounds"], c["findings"]), (0, []))
        md = self.ok("signals", "demo")
        self.assertIn("\n  - demo a round 1: proof: the proof shows a traceback. Catch: judgment "
                      "(reviews/a/001.md)\n", md)
        self.assertIn("\n  - demo b round 1: blocking: The error names no file, so nobody can find it. "
                      "Catch: a lint rule (reviews/b.md)\n", md)

    def test_failed_checks_counted_from_the_ledger_and_a_nebula_without_one(self):
        d = self.write_nebula([phase("a", checks=["test -f a.txt", "test -f b.txt"]), phase("b")])
        wt = self.start("a")
        self.commit_in(wt, "x.txt")
        self.ok("check", "demo", "a", code=1)
        self.commit_in(wt, "a.txt")
        self.ok("check", "demo", "a", code=1)
        self.ok("check", "demo", "a", code=1)
        self.commit_in(wt, "b.txt")
        self.ok("check", "demo", "a")
        self.ok("agent", "demo", "a", "coder", "abc123")
        transcript = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "p" / "s" / "subagents" / "agent-abc123.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("{}\n")
        self.ok("agent", "demo", "-", "reviewer", "def456")
        data = self.signals()
        a = self.phase_of(data, "a")
        x_sha, a_sha = (self.git("-C", str(wt), "rev-parse", f"HEAD~{n}") for n in (2, 1))
        self.assertEqual(a["failed_checks"], [
            {"scope": "check", "command": "test -f a.txt", "times": 1, "shas": [x_sha]},
            {"scope": "check", "command": "test -f b.txt", "times": 3, "shas": [x_sha, a_sha]}])
        self.assertEqual(self.phase_of(data, "b")["failed_checks"], [])
        # The event recorded no transcript; signals looks it up again.
        self.assertEqual(a["agents"], [{"role": "coder", "agent_id": "abc123", "transcript": str(transcript),
                                        "usage": None, "context": None}])
        self.assertEqual(self.nebula(data)["agents"], [{"role": "reviewer", "agent_id": "def456", "transcript": None,
                                                        "usage": None, "context": None}])
        self.assertTrue(self.nebula(data)["extras"]["ledger"])
        md = self.ok("signals")
        self.assertIn("\n  - check failed 3x: check: test -f b.txt\n", md)
        self.assertIn(f"\n  - agent coder abc123: tokens unknown, time unknown, {transcript}\n", md)
        self.assertIn("\nNebula agents:\n- reviewer def456: tokens unknown, time unknown, no transcript found\n", md)
        (d / "ledger.jsonl").unlink()
        data = self.signals()
        self.assertEqual(self.phase_of(data, "a")["failed_checks"], [])
        self.assertEqual(self.phase_of(data, "a")["agents"], [])
        self.assertEqual(self.nebula(data)["extras"], {"ledger": False, "judgements": 0})


class OutcomeTests(SignalsFixture):
    def test_merged_not_merged_and_unknown(self):
        d = self.write_nebula([phase("a"), phase("b"), phase("c", lands="false"), phase("d")])
        a = self.land("a", ["a.txt"])
        self.land("b", ["b.txt"])
        self.land("c", ["c.txt"])
        self.git("merge", "-q", "--no-ff", "-m", "Merge a", a[-1])
        data = self.signals()
        got = {p["id"]: p["outcome"]["merged"] for p in self.nebula(data)["phases"]}
        self.assertEqual(got, {"a": True, "b": False, "c": None, "d": None})
        self.assertEqual(self.nebula(data)["base"], "main")
        self.assertEqual(data["totals"]["merged"], 1)
        md = self.ok("signals")
        self.assertIn("- b (Phase b): passed, clean, 1 review round, first review passed, not merged", md)
        self.assertIn("- c (Phase c): passed, clean, 1 review round, first review passed, merge unknown, "
                      "does not land", md)
        state = json.loads((d / "state.json").read_text())
        state["base"] = "gone"
        (d / "state.json").write_text(json.dumps(state))
        data = self.signals()
        self.assertEqual(self.nebula(data)["base"], "gone")
        self.assertEqual({p["id"]: p["outcome"]["merged"] for p in self.nebula(data)["phases"]},
                         {"a": None, "b": None, "c": None, "d": None})

    def test_a_revert_of_any_commit_in_the_phase_range(self):
        self.write_nebula([phase("a"), phase("b")])
        first, second = self.land("a", ["x.txt", "y.txt"])
        self.land("b", ["z.txt"])
        self.git("merge", "-q", "--no-ff", "-m", "Merge demo", "quasar/demo")
        self.git("revert", "--no-edit", first)
        revert = self.git("rev-parse", "HEAD")
        data = self.signals()
        a, b = self.phase_of(data, "a"), self.phase_of(data, "b")
        self.assertEqual(a["outcome"]["reverts"], [{"sha": revert[:10], "subject": 'Revert "add x.txt"'}])
        self.assertEqual(a["outcome"]["follow_ups"], [])   # the revert is not a follow-up
        self.assertEqual(b["outcome"]["reverts"], [])
        self.assertEqual(data["totals"]["reverted"], 1)
        self.assertIn(f"merged, reverted by {revert[:10]} 'Revert \"add x.txt\"'", self.ok("signals"))

    def test_follow_ups_and_every_rule_that_excludes_one(self):
        self.write_nebula([phase("a")])
        a = self.land("a", ["f.txt"])
        # On the nebula branch, after the phase: excluded while the branch exists.
        self.git("checkout", "-q", "quasar/demo")
        on_branch = self.commit_main("f.txt", "branch\n", "tweak f on the nebula branch")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge demo", "quasar/demo")
        # A side branch merged in: its commit counts, the merge commit doesn't.
        self.git("checkout", "-q", "-b", "side")
        side = self.commit_main("f.txt", "side\n", "fix f on a side branch")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge side", "side")
        merge = self.git("rev-parse", "HEAD")
        other = self.commit_main("other.txt", "x\n", "touch another file")
        landed = int(self.git("log", "-1", "--format=%ct", a[-1]))
        late = self.commit_main("f.txt", "late\n", "much later fix",
                                env={"GIT_AUTHOR_DATE": f"@{landed + 31 * 86400} +0000"})
        fixes = [self.commit_main("f.txt", f"fix {i}\n", f"fix f {i}") for i in range(5)]
        follow_ups = self.phase_of(self.signals(), "a")["outcome"]["follow_ups"]
        shas = [f["sha"] for f in follow_ups]
        self.assertEqual(shas, [side[:10]] + [f[:10] for f in fixes[:4]])   # oldest first, at most 5
        for excluded in (on_branch, merge, other, late):
            self.assertNotIn(excluded[:10], shas)
        self.assertEqual(follow_ups[0], {"sha": side[:10], "date": self.git("log", "-1", "--format=%as", side),
                                         "subject": "fix f on a side branch"})
        self.assertIn(f"\n  - follow-up {side[:10]} {follow_ups[0]['date']}: fix f on a side branch\n",
                      self.ok("signals"))
        self.assertIn("merged, 5 follow-ups", self.ok("signals"))
        # Once the nebula branch is gone, the commit made on it is just another follow-up.
        self.git("branch", "-D", "quasar/demo")
        shas = [f["sha"] for f in self.phase_of(self.signals(), "a")["outcome"]["follow_ups"]]
        self.assertEqual(shas[0], on_branch[:10])

    def test_later_phases_never_count_as_follow_ups_after_the_branch_is_deleted(self):
        self.write_nebula([phase("a"), phase("b")])
        self.land("a", ["h.txt"])
        b = self.land("b", ["g.txt", "h.txt"])
        self.git("merge", "-q", "--no-ff", "-m", "Merge demo", "quasar/demo")
        self.git("branch", "-D", "quasar/demo")
        data = self.signals()
        self.assertEqual(self.phase_of(data, "a")["outcome"], {"merged": True, "reverts": [], "follow_ups": []})
        fix = self.commit_main("h.txt", "fixed\n", "fix h")
        self.assertEqual([f["sha"] for f in self.phase_of(self.signals(), "a")["outcome"]["follow_ups"]],
                         [fix[:10]])
        self.assertNotIn(f"follow-up {b[-1][:10]}", self.ok("signals"))


class NebulaTests(SignalsFixture):
    def test_comments_decisions_hardening_quotes_and_extras(self):
        d = self.write_nebula([phase("a"), phase("b")])
        (d / "nebula.md").write_text(NEBULA_MD.replace(
            "- Start small.", "- Start small,\n  then grow.\n  - a nested note\n\n- Keep it plain."))
        (d / "comments.json").write_text(json.dumps({"next": 3, "comments": [
            {"id": "c1", "quote": "Demonstrate", "section": "Goal", "resolved": False,
             "thread": [{"author": "you", "at": "t", "body": "Which part?"}]},
            {"id": "c2", "quote": "small", "section": "Decisions", "resolved": True,
             "thread": [{"author": "you", "at": "t", "body": "How small?"},
                        {"author": "agent", "at": "t", "body": "One phase."}]},
            {"id": "c3", "quote": "plain", "section": "Decisions", "resolved": False,
             "thread": [{"author": "agent", "at": "t", "body": "Noted."}]},
        ]}))
        (d / "judgements").mkdir()
        (d / "judgements" / "a.jsonl").write_text('{"kind": "review"}\n{"kind": "judge"}\n')
        (d / "judgements" / "b.jsonl").write_text('{"kind": "review"}\n')
        hard = self.write_nebula([phase("lint-errors", done=(
            "- Catches demo a round 2 and demo b round 10, as in demo a round 2.\n"
            "- Not elsewhere b round 1, not my-demo a round 1, not missing a round 3."))],
            name="demo-hardening-2")
        self.write_nebula([phase("x")], name="hardening")
        data = self.signals()
        n = self.nebula(data)
        self.assertEqual(n["comments"], [
            {"id": "c1", "section": "Goal", "quote": "Demonstrate", "resolved": False,
             "thread": [{"author": "you", "body": "Which part?"}]},
            {"id": "c2", "section": "Decisions", "quote": "small", "resolved": True,
             "thread": [{"author": "you", "body": "How small?"}, {"author": "agent", "body": "One phase."}]},
            {"id": "c3", "section": "Decisions", "quote": "plain", "resolved": False,
             "thread": [{"author": "agent", "body": "Noted."}]},
        ])
        self.assertEqual(n["decisions"], ["Start small, then grow. - a nested note", "Keep it plain."])
        self.assertEqual(n["extras"], {"ledger": False, "judgements": 3})
        self.assertEqual((n["hardening"], n["quotes"]), (False, []))
        h = self.nebula(data, "demo-hardening-2")
        self.assertEqual((h["hardening"], h["quotes"]), (True, ["demo a round 2", "demo b round 10"]))
        self.assertEqual(h["extras"], {"ledger": False, "judgements": 0})
        self.assertFalse(self.nebula(data, "hardening")["hardening"])
        self.assertEqual(data["totals"]["human_comments"], 2)
        self.assertEqual([x["name"] for x in data["nebulas"]], ["demo", "demo-hardening-2", "hardening"])
        md = self.ok("signals")
        for text in ("\n## demo-hardening-2: Demo nebula (hardening)\n",
                     "\nQuotes findings:\n- demo a round 2\n- demo b round 10\n",
                     "\n- c2 (resolved) in Decisions on 'small'\n  - you: How small?\n  - agent: One phase.\n",
                     "\nDecisions:\n- Start small, then grow. - a nested note\n- Keep it plain.\n",
                     "\nExtras: 3 judgements in judgements/\n"):
            self.assertIn(text, md)
        self.assertNotIn("Extras", md.split("## demo-hardening-2")[1].split("## hardening")[0])
        self.assertIn("2 human comments", md.splitlines()[-1])
        self.assertTrue(hard.is_dir())

    def test_request_sources_in_json_and_markdown(self):
        d = self.write_nebula([phase("a")])
        (d / "nebula.md").write_text(NEBULA_MD.replace("## Goal", """## Request
> (2026-12-01, the user) Make it faster,
> (not a source: a continuation line) and smaller.
> (2026-12-02, also not a source) still the first quote.

> (2026-12-03,  idea I3 ) Try the cheap variant.

> A quote with no date.

> (2026-12-04, dreamer Harden item) Catch it with a check.

## Goal""").replace("- Start small.", "- Start small.\n\n> (2026-12-05, after the Request) ignored."))
        self.write_nebula([phase("b")], name="plain")
        data = self.signals()
        self.assertEqual(self.nebula(data)["request_sources"], ["the user", "idea I3", "dreamer Harden item"])
        self.assertEqual(self.nebula(data, "plain")["request_sources"], [])
        md = self.ok("signals").splitlines()
        heading = md.index("## demo: Demo nebula")
        self.assertEqual(md[heading + 1], "Request from: the user; idea I3; dreamer Harden item")
        self.assertEqual([x for x in md if x.startswith("Request from:")],
                         ["Request from: the user; idea I3; dreamer Harden item"])
        self.assertTrue(md[md.index("## plain: Demo nebula") + 1].startswith("Approval: "))
        self.assertNotIn("faster", "\n".join(md))

    def test_a_broken_nebula_is_reported_not_fatal(self):
        d = self.write_nebula([phase("a")], name="broken")
        (d / "nebula.md").write_text("---\nbase: trunk\n---\nNo goal here.\n")
        (d / "phases" / "02-nogoal.md").write_text("---\nid: nogoal\ntitle: No goal\n---\nNothing.\n")
        (d / "phases" / "03-bad.md").write_text("---\nid: bad\n")
        (d / "phases" / "04-noid.md").write_text("---\ntitle: No id\n---\n## Goal\nx\n")
        (d / "comments.json").write_text("{not json")
        (d / "ledger.jsonl").write_text('not json\n{"event": "check", "phase": "a", "failed": "oops"}\n')
        self.assertEqual(self.run_cli("validate", "broken")[0], 1)
        s = self.write_nebula([phase("a")], name="stateful")
        (s / "state.json").write_text(json.dumps({"base": "main", "phases": {
            "ghost": {"status": "passed", "counts": {"checks": 2}, "commit": "f" * 40, "merge_index": 1},
            "a": {"status": "running"}}}))
        (d.parent / "stray").mkdir()
        data = self.signals()
        self.assertEqual([n["name"] for n in data["nebulas"]], ["broken", "stateful"])
        b = self.nebula(data, "broken")
        self.assertEqual((b["title"], b["base"], b["approval"], b["comments"], b["decisions"]),
                         ("broken", "trunk", "none", [], []))
        self.assertEqual([(p["id"], p["title"], p["status"]) for p in b["phases"]],
                         [("a", "Phase a", "pending"), ("nogoal", "No goal", "pending")])
        self.assertEqual(b["phases"][0]["failed_checks"], [])
        st = self.nebula(data, "stateful")
        self.assertEqual([(p["id"], p["title"], p["status"], p["lands"]) for p in st["phases"]],
                         [("a", "Phase a", "running", True), ("ghost", "ghost", "passed", True)])
        ghost = st["phases"][1]
        self.assertEqual(ghost["counts"], {"checks": 2, "failed_reviews": 0, "rebases": 0, "spec_defects": 0})
        self.assertEqual((ghost["clean"], ghost["outcome"]["merged"]), (True, None))
        self.assertIn("## broken: broken\nApproval: none. Base: trunk.", self.ok("signals"))


class CommandTests(SignalsFixture):
    def test_unknown_and_malformed_names_and_no_nebulas(self):
        out = self.ok("signals")
        self.assertEqual(out.splitlines(), ["# Signals for repo", "", "0 nebulas, 0 phases, 0 clean, "
                         "0 failed reviews, 0 spec defects, 0 human comments, 0 merged, 0 reverted; "
                         "first review passed for 0 of 0 phases; tokens unknown, median phase time unknown"])
        self.assertEqual(self.signals()["nebulas"], [])
        self.write_nebula([phase("a")])
        d = self.write_nebula([phase("a")], name="empty")
        (d / "nebula.md").unlink()
        for argv, message in ((["nope"], "error: no nebula named nope"),
                              (["demo", "empty"], "error: no nebula named empty"),
                              (["Bad_Name"], "error: nebula name 'Bad_Name' must be lowercase letters")):
            code, out = self.run_cli("signals", *argv)
            self.assertEqual(code, 1, out)
            self.assertIn(message, out)
        self.assertEqual([n["name"] for n in self.signals()["nebulas"]], ["demo"])
        self.assertEqual([n["name"] for n in self.signals("demo", "demo")["nebulas"]], ["demo"])
        # Run as a script, the module's errors are quasar's own: a message, not a traceback.
        proc = subprocess.run([sys.executable, str(Path(__file__).resolve().parent.parent / "scripts" / "quasar.py"),
                               "signals", "nope"], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (1, "", "error: no nebula named nope\n"))

    def test_the_command_changes_no_file_branch_or_ref(self):
        self.write_nebula([phase("a"), phase("b")])
        self.land("a", ["a.txt"], verdicts=("fail", "pass"))
        wt = self.start("b")
        self.commit_in(wt, "b.txt")
        self.git("merge", "-q", "--no-ff", "-m", "Merge demo", "quasar/demo")
        (self.repo / "untracked.txt").write_text("x\n")

        def snapshot():
            files = {str(p.relative_to(self.home)): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in sorted(self.home.rglob("*")) if p.is_file() and "worktrees" not in p.parts}
            return (self.git("status", "--porcelain"), self.git("for-each-ref"),
                    self.git("worktree", "list", "--porcelain"), files)

        for lock in self.home.rglob(".lock"):   # left by the run commands above
            lock.unlink()
        before = snapshot()
        for argv in (["signals"], ["signals", "--json"], ["signals", "demo", "--json"]):
            self.ok(*argv)
        self.assertEqual(snapshot(), before)
        self.assertEqual(list(self.home.rglob(".lock")), [])


class AuditLearningTests(SignalsFixture):
    def stdout_and_stderr(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_audit_learning_a_reverted_merge_commit_counts_as_a_revert(self):
        self.write_nebula([phase("a"), phase("b")])
        self.land("a", ["x.txt"])
        self.land("b", ["y.txt"])
        # A side branch merged first: the earliest merge is not always the phase's.
        self.git("checkout", "-q", "-b", "side")
        self.commit_main("side.txt", "s\n", "side work")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge side", "side")
        self.git("merge", "-q", "--no-ff", "-m", "Merge demo", "quasar/demo")
        merge = self.git("rev-parse", "HEAD")
        self.git("revert", "--no-edit", "-m", "1", merge)
        revert = self.git("rev-parse", "HEAD")
        subject = self.git("log", "-1", "--format=%s", revert)
        data = self.signals()
        for pid in "ab":
            o = self.phase_of(data, pid)["outcome"]
            self.assertEqual(o["reverts"], [{"sha": revert[:10], "subject": subject}], pid)
            self.assertEqual(o["follow_ups"], [], pid)
        self.assertEqual(data["totals"]["reverted"], 2)
        self.assertIn(f"merged, reverted by {revert[:10]}", self.ok("signals"))

    def test_audit_learning_reverting_another_merge_does_not_count(self):
        self.write_nebula([phase("a")])
        self.land("a", ["x.txt"])
        self.git("merge", "-q", "--ff-only", "quasar/demo")     # no merge commit for the phase
        self.git("checkout", "-q", "-b", "side")
        self.commit_main("x.txt", "side\n", "side change to x")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge side", "side")
        self.git("revert", "--no-edit", "-m", "1", "HEAD")
        o = self.phase_of(self.signals(), "a")["outcome"]
        self.assertEqual(o["reverts"], [])
        self.assertEqual([f["subject"] for f in o["follow_ups"]], ["side change to x", 'Revert "Merge side"'])

    def test_audit_learning_a_wrapped_hardening_quote_is_found(self):
        self.write_nebula([phase("a"), phase("b")])
        self.write_nebula([phase("lint", done=(
            "- Catches the finding in demo a\n  round 2, and in demo\n  b round\t10.\n"
            "- Also demo   a round\n\n3."))], name="demo-hardening")
        quotes = self.nebula(self.signals(), "demo-hardening")["quotes"]
        self.assertEqual(quotes, ["demo a round 2", "demo a round 3", "demo b round 10"])

    def test_audit_learning_corrupt_state_fields_are_skipped_with_warnings(self):
        d = self.write_nebula([phase("a"), phase("b")])
        self.land("a", ["x.txt"])
        self.land("b", ["y.txt"])
        self.git("merge", "-q", "--no-ff", "-m", "Merge demo", "quasar/demo")
        state = json.loads((d / "state.json").read_text())
        state["approval"] = {"fingerprint": "f", "at": "t"}
        clean = json.loads(json.dumps(state))
        del clean["approval"]
        del clean["phases"]["a"]["merge_index"]
        del clean["phases"]["b"]["counts"]["checks"]
        state["approval"] = "yes"
        state["phases"]["a"]["merge_index"] = "first"
        state["phases"]["b"]["counts"]["checks"] = "many"
        (d / "state.json").write_text(json.dumps(state))
        corrupt = [self.stdout_and_stderr("signals"), self.stdout_and_stderr("signals", "--json")]
        (d / "state.json").write_text(json.dumps(clean))
        expected = [self.stdout_and_stderr("signals"), self.stdout_and_stderr("signals", "--json")]
        for (out, err), (want, quiet) in zip(corrupt, expected):
            self.assertEqual(out, want)
            self.assertEqual(quiet, "")
            self.assertEqual(err.splitlines(), [
                "warning: signals: demo a: state.json's merge_index \"first\" is not valid; skipped",
                "warning: signals: demo b: state.json's counts.checks \"many\" is not valid; skipped",
                "warning: signals: demo -: state.json's approval \"yes\" is not valid; skipped",
            ])
        self.assertIn("Approval: none.", corrupt[0][0])

    def test_audit_learning_signals_survives_a_transcript_lookup_error(self):
        d = self.write_nebula([phase("a")])
        (d / "ledger.jsonl").write_text(json.dumps({"event": "agent", "phase": "a", "role": "coder",
                                                    "agent_id": "abc", "transcript": None}) + "\n")
        config = BrokenDir(self.tmp.name, "claude-config")
        (config / "projects").mkdir(parents=True)
        with mock.patch.object(ledger, "claude_config_dir", return_value=config):
            agents = self.phase_of(self.signals(), "a")["agents"]
        self.assertEqual(agents, [{"role": "coder", "agent_id": "abc", "transcript": None, "usage": None,
                                   "context": None}])

    def test_audit_learning_gather_lists_nebulas_through_lessons(self):
        self.write_nebula([phase("a")])
        self.write_nebula([phase("a")], name="other")
        with mock.patch.object(lessons, "nebula_names", wraps=lessons.nebula_names) as names:
            data = self.signals()
        names.assert_called_once_with(gitops.repo_root("."))
        self.assertEqual([n["name"] for n in data["nebulas"]], ["demo", "other"])
        source = (Path(__file__).resolve().parent.parent / "scripts" / "quasar_core" / "dream_signals.py").read_text()
        self.assertNotIn("iterdir()", source.split("def gather")[1].split("\ndef ")[0])


def usage(inp=0, create=0, read=0, out=0):
    return {"input_tokens": inp, "cache_creation_input_tokens": create, "cache_read_input_tokens": read,
            "output_tokens": out}


def request_lines(rid, ts, u, model="claude-test", parts=2):
    """One API request split over `parts` assistant lines that repeat its usage, as Claude Code
    writes them; only the last line's output count is final."""
    early = dict(u, output_tokens=1)
    return [{"type": "assistant", "requestId": rid, "timestamp": ts,
             "message": {"id": f"msg-{rid}", "model": model, "usage": early if i < parts - 1 else u}}
            for i in range(parts)]


class PhaseCostsTests(SignalsFixture):
    def transcript(self, agent_id, lines, raw=()):
        path = (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "p" / "s" / "subagents"
                / f"agent-{agent_id}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(x) + "\n" for x in lines) + "".join(r + "\n" for r in raw))
        return path

    def ledger(self, d, events):
        (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))

    def agent(self, ts, pid, role, agent_id, transcript=None):
        return {"ts": ts, "event": "agent", "phase": pid, "role": role, "agent_id": agent_id,
                "transcript": str(transcript) if transcript else None}

    def test_phase_costs_transcript_usage_counts_each_request_once(self):
        lines = [{"type": "user", "timestamp": "2026-12-03T10:00:00.000Z", "message": {"content": "go"}}]
        lines += request_lines("r1", "2026-12-03T10:00:05.000Z", usage(3, 1000, 20000, 400), parts=3)
        lines += request_lines("r2", "2026-12-03T10:01:00.000Z", usage(2, 500, 30000, 600))
        # No requestId: message.id joins the lines; neither id: the line counts alone.
        lines += [{"timestamp": "2026-12-03T10:02:00.000Z", "message": {"id": "m3", "usage": usage(out=5)}},
                  {"timestamp": "2026-12-03T10:02:01.000Z", "message": {"id": "m3", "usage": usage(out=50)}},
                  {"timestamp": "2026-12-03T10:03:00.000Z", "message": {"model": "claude-last", "usage": usage(1)}},
                  {"timestamp": "2026-12-03T10:03:30.000Z", "message": {"usage": usage(1)}},
                  {"timestamp": "2026-12-03T10:04:00.000Z", "type": "user"}]
        path = self.transcript("t1", lines, raw=["{not json", "[1, 2]", ""])
        got = ledger.transcript_usage(path)
        self.assertEqual(got, {
            "model": "claude-last", "requests": 5,
            "input_tokens": 3 + 2 + 1 + 1, "cache_creation_input_tokens": 1500,
            "cache_read_input_tokens": 50000, "output_tokens": 400 + 600 + 50,
            "started": "2026-12-03T10:00:00.000Z", "ended": "2026-12-03T10:04:00.000Z", "active_seconds": 240.0})

    def test_phase_costs_transcript_usage_missing_unreadable_or_without_usage(self):
        self.assertIsNone(ledger.transcript_usage(Path(self.tmp.name) / "missing.jsonl"))
        self.assertIsNone(ledger.transcript_usage(Path(self.tmp.name)))   # a folder can't be read
        only_times = self.transcript("t2", [{"timestamp": "2026-12-03T10:00:00Z", "type": "user"}], raw=["oops"])
        self.assertIsNone(ledger.transcript_usage(only_times))
        no_times = self.transcript("t3", [{"requestId": "r", "message": {"usage": usage(1, out=2)}}])
        self.assertEqual(ledger.transcript_usage(no_times)["started"], None)
        self.assertEqual(ledger.transcript_usage(no_times)["active_seconds"], None)
        self.assertEqual(ledger.transcript_usage(no_times)["output_tokens"], 2)

    def test_phase_costs_phase_and_nebula_time_and_tokens(self):
        d = self.write_nebula([phase("a"), phase("b", lands="false"), phase("c")])
        ta = self.transcript("aa", request_lines("r1", "2026-12-03T10:01:00Z", usage(10, 1000, 9000, 500))
                             + request_lines("r2", "2026-12-03T10:05:00Z", usage(10, 0, 10000, 300)))
        tb = self.transcript("bb", request_lines("r1", "2026-12-03T11:00:00Z", usage(5, 100, 200, 50)))
        tn = self.transcript("nn", request_lines("r1", "2026-12-03T09:00:00Z", usage(1, 2, 3, 4)))
        self.ledger(d, [
            self.agent("2026-12-03T09:00:00Z", "b", "spec-reviewer", "bb", tb),
            self.agent("2026-12-03T09:00:00Z", "-", "spec-reviewer", "nn", tn),
            {"ts": "2026-12-03T10:00:00Z", "event": "start", "phase": "a"},
            self.agent("2026-12-03T10:00:01Z", "a", "coder", "aa", ta),
            self.agent("2026-12-03T10:06:00Z", "a", "reviewer", "gone"),
            {"ts": "2026-12-03T10:07:00Z", "event": "land", "phase": "a", "outcome": "behind"},
            {"ts": "2026-12-03T10:08:00Z", "event": "start", "phase": "a"},
            {"ts": "2026-12-03T10:12:00Z", "event": "land", "phase": "a", "outcome": "landed"},
            {"ts": "2026-12-03T10:20:00Z", "event": "start", "phase": "b"},
            {"ts": "2026-12-03T11:32:30Z", "event": "land", "phase": "b", "outcome": "passed-no-land"},
            {"ts": "2026-12-03T12:00:00Z", "event": "start", "phase": "c"},
            {"ts": "2026-12-03T12:30:00Z", "event": "land", "phase": "c", "outcome": "needs-review"},
        ])
        data = self.signals()
        a, b, c = (self.phase_of(data, p) for p in "abc")
        self.assertEqual(a["time"], {"started": "2026-12-03T10:00:00Z", "passed": "2026-12-03T10:12:00Z",
                                     "wall_seconds": 720.0})
        self.assertEqual(b["time"]["wall_seconds"], 4350.0)
        self.assertEqual(c["time"], {"started": "2026-12-03T12:00:00Z", "passed": None, "wall_seconds": None})
        self.assertEqual(a["tokens"], {"input": 20, "cache_creation": 1000, "cache_read": 19000, "output": 800,
                                       "total": 20820, "agents_with_usage": 1, "agents_without_usage": 1})
        self.assertEqual([(x["role"], x["usage"] and x["usage"]["requests"]) for x in a["agents"]],
                         [("coder", 2), ("reviewer", None)])
        self.assertEqual(a["agents"][0]["usage"]["active_seconds"], 240.0)
        self.assertEqual(b["tokens"]["total"], 355)   # the spec reviewer recorded while planning counts
        self.assertEqual(c["tokens"], {"input": None, "cache_creation": None, "cache_read": None, "output": None,
                                       "total": None, "agents_with_usage": 0, "agents_without_usage": 0})
        n = self.nebula(data)
        self.assertEqual(n["time"], {"started": "2026-12-03T10:00:00Z", "passed": None, "wall_seconds": None})
        self.assertEqual(n["tokens"], {"input": 26, "cache_creation": 1102, "cache_read": 19203, "output": 854,
                                       "total": 21185, "agents_with_usage": 3, "agents_without_usage": 1})
        md = self.ok("signals")
        self.assertIn(", merge unknown, time 12m, tokens 21k (output 800), 1 of 2 agents unrecorded\n", md)
        self.assertIn(", does not land, time 1h 12m, tokens 355 (output 50)\n", md)
        self.assertIn("- c (Phase c): pending, no reviews, merge unknown, time unknown, tokens unknown\n", md)
        self.assertIn(f"\n  - agent coder aa: tokens 21k (output 800), time 4m, {ta}\n", md)
        self.assertIn("\n  - agent reviewer gone: tokens unknown, time unknown, no transcript found\n", md)
        self.assertIn("\nApproval: none. Base: main. Time unknown, tokens 21k (output 854), "
                      "1 of 4 agents unrecorded.\n", md)
        with open(d / "ledger.jsonl", "a") as f:
            f.write(json.dumps({"ts": "2026-12-03T13:00:00Z", "event": "land", "phase": "c",
                                "outcome": "landed"}) + "\n")
        data = self.signals()
        self.assertEqual(self.nebula(data)["time"], {"started": "2026-12-03T10:00:00Z",
                                                     "passed": "2026-12-03T13:00:00Z", "wall_seconds": 10800.0})
        self.assertIn("Approval: none. Base: main. Time 3h 0m, ", self.ok("signals"))

    def test_phase_costs_a_ledger_without_agent_or_land_events_and_no_ledger(self):
        d = self.write_nebula([phase("a")])
        self.ledger(d, [{"ts": "2026-12-03T10:00:00Z", "event": "start", "phase": "a"},
                        {"ts": "not a time", "event": "start", "phase": "a"},
                        {"ts": "2026-12-03T10:01:00Z", "event": "check", "phase": "a", "failed": []}])
        data = self.signals()
        a = self.phase_of(data, "a")
        self.assertEqual(a["time"], {"started": "2026-12-03T10:00:00Z", "passed": None, "wall_seconds": None})
        self.assertEqual((a["tokens"]["total"], a["tokens"]["agents_without_usage"]), (None, 0))
        self.assertEqual(self.nebula(data)["time"]["wall_seconds"], None)
        self.assertEqual((data["totals"]["tokens"], data["totals"]["phases_timed"],
                          data["totals"]["median_phase_seconds"]), (None, 0, None))
        (d / "ledger.jsonl").unlink()
        data = self.signals()
        self.assertEqual(self.phase_of(data, "a")["time"], {"started": None, "passed": None, "wall_seconds": None})
        self.assertEqual(self.nebula(data)["time"], {"started": None, "passed": None, "wall_seconds": None})
        md = self.ok("signals")
        self.assertIn("\nApproval: none. Base: main. Time unknown, tokens unknown.\n", md)
        self.assertIn("- a (Phase a): pending, no reviews, merge unknown, time unknown, tokens unknown\n", md)
        self.assertTrue(md.rstrip("\n").endswith("; tokens unknown, median phase time unknown"))

    def test_phase_costs_totals_line(self):
        one = self.write_nebula([phase("a"), phase("b")])
        two = self.write_nebula([phase("x")], name="other")
        t = self.transcript("big", request_lines("r", "2026-12-03T10:00:00Z", usage(74, 162000, 4000000, 66000)))
        self.ledger(one, [
            {"ts": "2026-12-03T10:00:00Z", "event": "start", "phase": "a"},
            self.agent("2026-12-03T10:00:00Z", "a", "coder", "big", t),
            {"ts": "2026-12-03T10:18:00Z", "event": "land", "phase": "a", "outcome": "landed"},
            {"ts": "2026-12-03T10:20:00Z", "event": "start", "phase": "b"},
            {"ts": "2026-12-03T10:20:45Z", "event": "land", "phase": "b", "outcome": "landed"}])
        self.ledger(two, [
            {"ts": "2026-12-03T10:00:00Z", "event": "start", "phase": "x"},
            self.agent("2026-12-03T10:00:00Z", "x", "coder", "none"),
            {"ts": "2026-12-03T11:00:00Z", "event": "land", "phase": "x", "outcome": "passed-no-land"}])
        data = self.signals()
        self.assertEqual(data["totals"]["tokens"], {
            "input": 74, "cache_creation": 162000, "cache_read": 4000000, "output": 66000, "total": 4228074,
            "agents_with_usage": 1, "agents_without_usage": 1})
        self.assertEqual((data["totals"]["phases_timed"], data["totals"]["median_phase_seconds"]), (3, 1080.0))
        self.assertEqual(self.nebula(data, "other")["tokens"]["total"], None)
        self.assertEqual(self.ok("signals").splitlines()[-1],
                         "2 nebulas, 3 phases, 0 clean, 0 failed reviews, 0 spec defects, 0 human comments, "
                         "0 merged, 0 reverted; first review passed for 0 of 0 phases; "
                         "tokens 4.2M (output 66k), median phase time 18m over 3 phases")

    def test_phase_costs_duration_and_count_formats(self):
        from quasar_core import dream_signals
        self.assertEqual([dream_signals.duration(s) for s in (None, 0, 44.6, 59.4, 60, 240, 3599, 4320, 90000)],
                         ["unknown", "0s", "45s", "59s", "1m", "4m", "59m", "1h 12m", "25h 0m"])
        self.assertEqual([dream_signals.count(n) for n in (0, 999, 1000, 1234, 66000, 162400, 999_499, 999_500,
                                                           4_049_999)],
                         ["0", "999", "1.0k", "1.2k", "66k", "162k", "999k", "1.0M", "4.0M"])

    def test_phase_costs_demo(self):
        d = self.write_nebula([phase("parser"), phase("docs", lands="false")])
        coder = self.transcript("c0ffee", [{"type": "user", "timestamp": "2026-12-03T10:00:30Z"}]
                                + [line for i in range(37) for line in request_lines(
                                    f"req{i}", f"2026-12-03T10:{1 + i // 3:02d}:00Z",
                                    usage(2, 4400, 108000, 1800))])
        reviewer = self.transcript("beef01", request_lines("r1", "2026-12-03T10:14:00Z", usage(3, 21000, 40000, 2500))
                                   + request_lines("r2", "2026-12-03T10:17:10Z", usage(1, 900, 61000, 1200)))
        writer = self.transcript("d0c5", request_lines("r1", "2026-12-03T10:20:00Z", usage(4, 9000, 30000, 4000))
                                 + request_lines("r2", "2026-12-03T10:24:45Z", usage(1, 300, 39000, 900)))
        self.ledger(d, [
            {"ts": "2026-12-03T10:00:00Z", "event": "start", "phase": "parser"},
            self.agent("2026-12-03T10:00:05Z", "parser", "coder", "c0ffee", coder),
            self.agent("2026-12-03T10:13:50Z", "parser", "reviewer", "beef01", reviewer),
            {"ts": "2026-12-03T10:18:00Z", "event": "land", "phase": "parser", "outcome": "landed"},
            {"ts": "2026-12-03T10:19:00Z", "event": "start", "phase": "docs"},
            self.agent("2026-12-03T10:19:30Z", "docs", "coder", "d0c5", writer),
            self.agent("2026-12-03T10:25:00Z", "docs", "reviewer", "lost"),
            {"ts": "2026-12-03T10:26:30Z", "event": "land", "phase": "docs", "outcome": "passed-no-land"}])
        (d / "state.json").write_text(json.dumps({"base": "main", "phases": {
            "parser": {"status": "passed"}, "docs": {"status": "passed"}}}))
        md = self.ok("signals").rstrip("\n")
        for path in (coder, reviewer, writer):
            md = md.replace(f", {path}", "")
        print("\n" + md)
        self.assertLess(len(md.splitlines()), 40)
        self.assertNotIn(self.tmp.name, md)
        self.assertNotIn(str(Path.home()), md)
        self.assertNotRegex(md, r"(^|\s)/\w")
        self.assertIn("- parser (Phase parser): passed, clean, no reviews, merge unknown, time 18m, "
                      "tokens 4.4M (output 70k)\n  - agent coder c0ffee: tokens 4.2M (output 67k), time 12m\n", md)
        self.assertIn("Approval: none. Base: main. Time 26m, tokens 4.4M (output 75k), 1 of 4 agents unrecorded.", md)
        self.assertTrue(md.endswith("; tokens 4.4M (output 75k), median phase time 12m over 2 phases"))



def call_line(use_id, name, tool_input, rid=None):
    """An assistant line that calls one tool."""
    return {"type": "assistant", "requestId": rid or f"req-{use_id}",
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": use_id, "name": name, "input": tool_input}]}}


def result_line(use_id, content):
    """A user line that carries one tool result; `use_id` None leaves out `tool_use_id`."""
    block = {"type": "tool_result", "content": content}
    if use_id is not None:
        block["tool_use_id"] = use_id
    return {"type": "user", "message": {"role": "user", "content": [block]}}


def image_block():
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}


class ContextTests(SignalsFixture):
    transcript = PhaseCostsTests.transcript
    ledger = PhaseCostsTests.ledger
    agent = PhaseCostsTests.agent

    def context(self, lines, raw=()):
        return ledger.transcript_context(self.transcript("ctx", lines, raw))

    def test_repeated_read_counts_once_as_repeated(self):
        read = {"file_path": "/repo/a.py"}
        got = self.context([call_line("t1", "Read", read), result_line("t1", "x" * 1800),
                            call_line("t2", "Read", {"file_path": "/repo/a.py"}), result_line("t2", "x" * 1800),
                            call_line("t3", "Read", {"file_path": "/repo/a.py", "offset": 1}),
                            result_line("t3", "x" * 1800),
                            call_line("t4", "Bash", read), result_line("t4", "x" * 1800),
                            call_line("t5", "Read", read), result_line("t5", "x" * 1800)])
        self.assertEqual(got, {"results": 5, "result_chars": 9000, "largest_chars": 1800, "largest_tool": "Read",
                               "repeated": 2, "repeated_chars": 3600, "images": 0})

    def test_input_compared_as_canonical_json(self):
        got = self.context([call_line("t1", "Grep", {"pattern": "x", "path": "src"}), result_line("t1", "hit"),
                            call_line("t2", "Grep", {"path": "src", "pattern": "x"}), result_line("t2", "hit")])
        self.assertEqual((got["repeated"], got["repeated_chars"]), (1, 3))

    def test_same_input_with_different_text_is_not_repeated(self):
        read = {"file_path": "/repo/a.py"}
        got = self.context([call_line("t1", "Read", read), result_line("t1", "old text"),
                            call_line("t2", "Read", read), result_line("t2", "new text!")])
        self.assertEqual((got["results"], got["repeated"], got["repeated_chars"]), (2, 0, 0))
        self.assertEqual((got["largest_chars"], got["largest_tool"]), (9, "Read"))

    def test_a_repeated_line_of_one_request_is_not_double_counted(self):
        call = call_line("t1", "Bash", {"command": "make"})
        result = result_line("t1", "y" * 500)
        got = self.context([call, call, result, result, result])
        self.assertEqual(got, {"results": 1, "result_chars": 500, "largest_chars": 500, "largest_tool": "Bash",
                               "repeated": 0, "repeated_chars": 0, "images": 0})

    def test_string_and_list_content_and_images(self):
        got = self.context([
            call_line("t1", "Bash", {"command": "ls"}), result_line("t1", "abc"),
            call_line("t2", "Read", {"file_path": "/repo/shot.png"}),
            result_line("t2", [image_block(), {"type": "text", "text": "12345"}, {"type": "text", "text": "678"},
                               image_block(), "not a block", {"type": "text"}]),
            call_line("t3", "Read", {"file_path": "/repo/empty"}), result_line("t3", None)])
        self.assertEqual(got, {"results": 3, "result_chars": 11, "largest_chars": 8, "largest_tool": "Read",
                               "repeated": 0, "repeated_chars": 0, "images": 2})

    def test_unmatched_and_idless_results(self):
        got = self.context([result_line("orphan", "z" * 40), result_line(None, "w" * 40),
                            result_line(None, "w" * 40), call_line("t1", "Bash", {"command": "ls"}),
                            result_line("t1", "v" * 40)])
        # The first of the tied largest results wins; results without an id are never merged or repeats.
        self.assertEqual(got, {"results": 4, "result_chars": 160, "largest_chars": 40, "largest_tool": "?",
                               "repeated": 0, "repeated_chars": 0, "images": 0})

    def test_missing_unreadable_or_result_free_file_and_non_json_lines(self):
        self.assertIsNone(ledger.transcript_context(Path(self.tmp.name) / "missing.jsonl"))
        self.assertIsNone(ledger.transcript_context(Path(self.tmp.name)))   # a folder can't be read
        self.assertIsNone(self.context(request_lines("r1", "2026-12-03T10:00:00Z", usage(1, 2, 3, 4))
                                       + [call_line("t1", "Bash", {"command": "ls"})], raw=["oops"]))
        got = self.context([call_line("t1", "Bash", {"command": "ls"}), result_line("t1", "ok")],
                           raw=["{not json", "[1, 2]", '"text"', "", '{"message": "not a dict"}',
                                '{"message": {"content": "plain"}}'])
        self.assertEqual((got["results"], got["result_chars"], got["largest_tool"]), (1, 2, "Bash"))

    def test_signals_shows_context_for_an_agent_with_a_transcript_and_never_its_text(self):
        secret = "SECRET-FILE-TEXT-7f3a"
        d = self.write_nebula([phase("a")])
        read = {"file_path": "/repo/" + secret}
        t = self.transcript("aa", request_lines("r1", "2026-12-03T10:01:00Z", usage(10, 1000, 9000, 500))
                            + [call_line("t1", "Read", read), result_line("t1", secret * 1000),
                               call_line("t2", "Read", read), result_line("t2", secret * 1000),
                               call_line("t3", "Bash", {"command": "ls"}),
                               result_line("t3", [{"type": "text", "text": secret}, image_block()])])
        self.ledger(d, [self.agent("2026-12-03T10:00:01Z", "a", "coder", "aa", t),
                        self.agent("2026-12-03T10:06:00Z", "a", "reviewer", "gone")])
        raw_json = self.ok("signals", "--json")
        coder, reviewer = self.phase_of(json.loads(raw_json), "a")["agents"]
        self.assertEqual(coder["context"], {"results": 3, "result_chars": 42021, "largest_chars": 21000,
                                            "largest_tool": "Read", "repeated": 1, "repeated_chars": 21000,
                                            "images": 1})
        self.assertIsNone(reviewer["context"])
        md = self.ok("signals")
        self.assertIn(f"\n  - agent coder aa: tokens 11k (output 500), time 0s, context: 3 results (42k chars), "
                      f"largest 21k chars (Read), 1 repeated (21k chars), 1 images, {t}\n", md)
        self.assertIn("\n  - agent reviewer gone: tokens unknown, time unknown, no transcript found\n", md)
        from quasar_core import dream_signals
        for text in (raw_json, md, dream_signals.markdown(json.loads(raw_json))):
            self.assertNotIn(secret, text)
            self.assertNotIn("/repo/", text)

    def test_agent_line_without_context_key(self):
        from quasar_core import dream_signals
        self.assertEqual(dream_signals._agent_line({"role": "coder", "agent_id": "x", "transcript": None,
                                                    "usage": None}),
                         "coder x: tokens unknown, time unknown, no transcript found")


class FrictionTests(SignalsFixture):
    def land_with_friction(self, pid, friction, verdicts=("pass",)):
        wt = self.start(pid)
        sha = self.commit_in(wt, f"{pid}.txt")
        self.ok("check", "demo", pid)
        for verdict in verdicts:
            self.report.write_text(FAILED_ROUND.format(sha=sha) if verdict == "fail" else "PASS\n")
            self.ok("review", "demo", pid, sha, verdict, "--report", str(self.report))
        self.ok("land", "demo", pid, sha, *(["--friction", friction] if friction is not None else []))

    def test_friction_in_signals_json_and_markdown(self):
        self.write_nebula([phase(p) for p in "abcde"])
        self.land_with_friction("a", "the full test suite took 3 minutes per check", verdicts=("fail", "pass"))
        self.land_with_friction("b", None)
        self.land_with_friction("c", "none")
        self.land_with_friction("d", "  None. ")
        data = self.signals()
        self.assertEqual({p["id"]: p["friction"] for p in self.nebula(data)["phases"]},
                         {"a": "the full test suite took 3 minutes per check",
                          "b": None, "c": None, "d": None, "e": None})
        md = self.ok("signals").splitlines()
        a = next(i for i, x in enumerate(md) if x.startswith("- a "))
        self.assertEqual(md[a + 1], "  - friction: the full test suite took 3 minutes per check")
        self.assertTrue(md[a + 2].startswith("  - demo a round 1: "), md[a + 2])
        self.assertEqual([x for x in md if "friction" in x],
                         ["  - friction: the full test suite took 3 minutes per check"])
        for pid in "bcde":
            line = next(i for i, x in enumerate(md) if x.startswith(f"- {pid} "))
            self.assertFalse(md[line + 1].startswith("  - friction"), md[line + 1])

    def test_friction_from_state_that_is_not_text_or_spans_lines(self):
        d = self.write_nebula([phase("a"), phase("b")])
        (d / "state.json").write_text(json.dumps({"base": "main", "phases": {
            "a": {"status": "passed", "friction": "slow checks;\n  a confusing error"},
            "b": {"status": "passed", "friction": ["not", "text"]}}}))
        data = self.signals()
        self.assertEqual(self.phase_of(data, "a")["friction"], "slow checks; a confusing error")
        self.assertIsNone(self.phase_of(data, "b")["friction"])
        self.assertIn("\n  - friction: slow checks; a confusing error\n", self.ok("signals"))

    def test_friction_demo(self):
        self.write_nebula([phase("parser"), phase("docs")])
        self.land_with_friction("parser", "each check ran the 3-minute suite; the spec didn't say "
                                          "where the fixtures live", verdicts=("fail", "pass"))
        self.land_with_friction("docs", "none")
        md = self.ok("signals").rstrip("\n")
        md = re.sub(r"(?i)(time) \d+s", r"\1 <s>", md)
        print("\n" + md)
        self.assertNotIn(self.tmp.name, md)
        self.assertNotIn(str(Path.home()), md)
        self.assertNotRegex(md, r"(^|\s)/\w")
        self.assertIn("\n  - friction: each check ran the 3-minute suite; the spec didn't say where the "
                      "fixtures live\n  - demo parser round 1: ", md)


START_SHA, PASS_SHA = "5" * 40, "6" * 40


class EvidenceTests(SignalsFixture):
    transcript = PhaseCostsTests.transcript
    ledger = PhaseCostsTests.ledger
    agent = PhaseCostsTests.agent

    def review(self, ts, pid, round_, verdict="fail"):
        return {"ts": ts, "event": "review", "phase": pid, "sha": "1" * 40, "verdict": verdict, "round": round_}

    def rounds(self, d, pid, *texts):
        folder = d / "reviews" / pid
        folder.mkdir(parents=True)
        for i, text in enumerate(texts, 1):
            (folder / f"{i:03d}.md").write_text(text.format(sha=f"{i}" * 40))
        return folder

    def test_each_round_has_its_file_verdict_and_the_reviewer_before_it_in_ledger_order(self):
        d = self.write_nebula([phase("a"), phase("b")])
        folder = self.rounds(d, "a", FAILED_ROUND, BLOCKING_ROUND, PASSED_ROUND)
        first = self.transcript("rev1", [])
        second = self.transcript("rev2", [])
        coder = self.transcript("cod1", [])
        self.ledger(d, [
            self.agent("2026-12-03T10:00:00Z", "a", "coder", "cod1", coder),
            self.agent("2026-12-03T10:01:00Z", "a", "reviewer", "rev1", first),
            self.agent("2026-12-03T10:01:30Z", "b", "reviewer", "other-phase"),
            self.review("2026-12-03T10:02:00Z", "a", 1),
            self.agent("2026-12-03T10:03:00Z", "a", "reviewer", "rev2-stale"),
            self.agent("2026-12-03T10:03:30Z", "a", "reviewer", "rev2", second),
            self.agent("2026-12-03T10:03:40Z", "-", "reviewer", "nebula-level"),
            self.review("2026-12-03T10:04:00Z", "a", 2),
            self.review("2026-12-03T10:05:00Z", "a", 3, "pass"),
            self.agent("2026-12-03T10:06:00Z", "a", "coder", "cod2"),
        ])
        ev = self.phase_of(self.signals(), "a")["evidence"]
        self.assertEqual(ev["folder"], str(d))
        self.assertEqual(ev["rounds"], [
            {"round": 1, "verdict": "fail", "sha": "1" * 40, "file": str(folder / "001.md"),
             "reviewer": {"agent_id": "rev1", "transcript": str(first)}},
            {"round": 2, "verdict": "fail", "sha": "2" * 40, "file": str(folder / "002.md"),
             "reviewer": {"agent_id": "rev2", "transcript": str(second)}},
            # No reviewer was recorded between round 2's review event and round 3's.
            {"round": 3, "verdict": "pass", "sha": "3" * 40, "file": str(folder / "003.md"), "reviewer": None},
        ])
        self.assertEqual(ev["coders"], [{"agent_id": "cod1", "transcript": str(coder)},
                                        {"agent_id": "cod2", "transcript": None}])
        self.assertEqual([f["file"] for f in self.phase_of(self.signals(), "a")["findings"]],
                         [str(folder / "001.md")] * 2 + [str(folder / "002.md")])

    def test_a_round_without_a_review_event_or_reviewer_has_no_reviewer(self):
        d = self.write_nebula([phase("a")])
        self.rounds(d, "a", FAILED_ROUND, PASSED_ROUND)
        self.ledger(d, [self.agent("2026-12-03T10:01:00Z", "a", "coder", "cod1"),
                        self.review("2026-12-03T10:02:00Z", "a", 1),
                        self.agent("2026-12-03T10:03:00Z", "a", "reviewer", "late")])
        rounds = self.phase_of(self.signals(), "a")["evidence"]["rounds"]
        self.assertEqual([(r["round"], r["reviewer"]) for r in rounds], [(1, None), (2, None)])

    def test_an_old_nebula_with_a_single_review_file(self):
        d = self.write_nebula([phase("a")])
        (d / "reviews").mkdir()
        (d / "reviews" / "a.md").write_text(BLOCKING_ROUND.format(sha="4" * 40))
        data = self.signals()
        a = self.phase_of(data, "a")
        self.assertEqual(a["evidence"]["rounds"], [{"round": 1, "verdict": "fail", "sha": "4" * 40,
                                                    "file": str(d / "reviews" / "a.md"), "reviewer": None}])
        self.assertEqual([f["file"] for f in a["findings"]], [str(d / "reviews" / "a.md")])
        md = self.ok("signals").splitlines()
        line = md.index("  - evidence: 1 review round in reviews/a.md")
        self.assertTrue(md[line - 1].endswith(" Catch: a lint rule (reviews/a.md)"), md[line - 1])

    def test_diff_needs_both_start_sha_and_commit(self):
        d = self.write_nebula([phase(p) for p in "abcde"])
        (d / "state.json").write_text(json.dumps({"base": "main", "phases": {
            "a": {"status": "passed", "start_sha": START_SHA, "commit": PASS_SHA},
            "b": {"status": "running", "start_sha": START_SHA},
            "c": {"status": "passed", "commit": PASS_SHA},
            "d": {"status": "passed", "start_sha": START_SHA, "commit": None}}}))
        data = self.signals()
        self.assertEqual({p["id"]: p["evidence"]["diff"] for p in self.nebula(data)["phases"]},
                         {"a": f"{START_SHA}..{PASS_SHA}", "b": None, "c": None, "d": None, "e": None})
        md = self.ok("signals")
        self.assertIn("\n  - evidence: diff 5555555555..6666666666\n", md)
        self.assertEqual(md.count("  - evidence: "), 1)

    def test_defect_reports_in_file_name_order(self):
        d = self.write_nebula([phase("a"), phase("b")])
        folder = d / "defects" / "a"
        folder.mkdir(parents=True)
        for name in ("010.md", "002.md", "001.md", "notes.txt", "1.md"):
            (folder / name).write_text("SPEC-DEFECT\n")
        (d / "defects" / "b").mkdir()
        (d / "defects" / "b" / "001.md").write_text("SPEC-DEFECT\n")
        data = self.signals()
        self.assertEqual(self.phase_of(data, "a")["evidence"]["defects"],
                         [str(folder / n) for n in ("001.md", "002.md", "010.md")])
        md = self.ok("signals")
        self.assertIn("\n  - evidence: 3 defect reports in defects/a/\n", md)
        self.assertIn("\n  - evidence: 1 defect report in defects/b/\n", md)

    def test_failed_checks_keep_the_distinct_commits_they_failed_at(self):
        d = self.write_nebula([phase("a")])
        failed = [{"scope": "check", "command": "make test"}]
        self.ledger(d, [
            {"event": "check", "phase": "a", "sha": "a" * 40, "ok": False, "failed": failed},
            {"event": "check", "phase": "a", "ok": False, "failed": failed},
            {"event": "check", "phase": "a", "sha": 7, "ok": False, "failed": failed},
            {"event": "check", "phase": "a", "sha": "b" * 40, "ok": False, "failed": failed * 2},
            {"event": "check", "phase": "a", "sha": "a" * 40, "ok": False, "failed": failed},
            {"event": "check", "phase": "a", "sha": "c" * 40, "ok": True},
        ])
        self.assertEqual(self.phase_of(self.signals(), "a")["failed_checks"], [
            {"scope": "check", "command": "make test", "times": 5, "shas": ["a" * 40, "b" * 40]}])

    def test_a_nebula_without_a_ledger_or_records(self):
        d = self.write_nebula([phase("a")])
        self.rounds(d, "a", FAILED_ROUND)
        a = self.phase_of(self.signals(), "a")
        self.assertEqual(a["evidence"], {
            "folder": str(d), "rounds": [{"round": 1, "verdict": "fail", "sha": "1" * 40,
                                          "file": str(d / "reviews" / "a" / "001.md"), "reviewer": None}],
            "coders": [], "defects": [], "diff": None})
        (d / "reviews" / "a" / "001.md").unlink()
        a = self.phase_of(self.signals(), "a")
        self.assertEqual(a["evidence"], {"folder": str(d), "rounds": [], "coders": [], "defects": [],
                                         "diff": None})
        self.assertNotIn("  - evidence: ", self.ok("signals"))

    def test_coders_alone_give_no_evidence_line(self):
        d = self.write_nebula([phase("a")])
        self.ledger(d, [self.agent("2026-12-03T10:00:00Z", "a", "coder", "cod1")])
        self.assertEqual(self.phase_of(self.signals(), "a")["evidence"]["coders"],
                         [{"agent_id": "cod1", "transcript": None}])
        self.assertNotIn("  - evidence: ", self.ok("signals"))

    def test_evidence_demo(self):
        d = self.write_nebula([phase("parser"), phase("docs")])
        self.rounds(d, "parser", FAILED_ROUND, PASSED_ROUND)
        (d / "reviews" / "docs.md").write_text(PASSED_ROUND.format(sha="9" * 40))
        (d / "defects" / "parser").mkdir(parents=True)
        (d / "defects" / "parser" / "001.md").write_text("SPEC-DEFECT\n")
        (d / "state.json").write_text(json.dumps({"base": "main", "phases": {
            "parser": {"status": "passed", "start_sha": START_SHA, "commit": PASS_SHA,
                       "counts": {"checks": 2, "failed_reviews": 1, "spec_defects": 1},
                       "friction": "the fixtures were hard to find"},
            "docs": {"status": "passed"}}}))
        coder = self.transcript("c0ffee", request_lines("r1", "2026-12-03T10:01:00Z", usage(2, 4400, 108000, 1800)))
        first = self.transcript("beef01", request_lines("r1", "2026-12-03T10:10:00Z", usage(3, 2100, 4000, 250)))
        second = self.transcript("beef02", request_lines("r1", "2026-12-03T10:20:00Z", usage(1, 900, 6100, 120)))
        self.ledger(d, [
            {"ts": "2026-12-03T10:00:00Z", "event": "start", "phase": "parser"},
            self.agent("2026-12-03T10:00:05Z", "parser", "coder", "c0ffee", coder),
            {"ts": "2026-12-03T10:05:00Z", "event": "check", "phase": "parser", "sha": "7" * 40, "ok": False,
             "failed": [{"scope": "check", "command": "python3 -m unittest"}]},
            self.agent("2026-12-03T10:09:50Z", "parser", "reviewer", "beef01", first),
            self.review("2026-12-03T10:12:00Z", "parser", 1),
            self.agent("2026-12-03T10:19:50Z", "parser", "reviewer", "beef02", second),
            self.review("2026-12-03T10:22:00Z", "parser", 2, "pass"),
            {"ts": "2026-12-03T10:23:00Z", "event": "land", "phase": "parser", "outcome": "landed"}])
        data = self.signals()
        parser = self.phase_of(data, "parser")
        self.assertEqual([(r["round"], r["verdict"], r["reviewer"]["agent_id"]) for r in parser["evidence"]["rounds"]],
                         [(1, "fail", "beef01"), (2, "pass", "beef02")])
        self.assertEqual(parser["failed_checks"][0]["shas"], ["7" * 40])
        md = self.ok("signals").rstrip("\n")
        for path in (coder, first, second):
            md = md.replace(f", {path}", "")
        print("\n" + md)
        self.assertNotIn(self.tmp.name, md)
        self.assertNotIn(str(Path.home()), md)
        self.assertNotRegex(md, r"(^|\s)/\w")
        lines = md.splitlines()
        at = lines.index(next(x for x in lines if x.startswith("- parser ")))
        self.assertEqual(lines[at + 1:at + 7], [
            "  - friction: the fixtures were hard to find",
            '  - demo parser round 1: [FAIL] The parser reads an empty file: it raises on "". '
            'Catch: a test that parses "" (reviews/parser/001.md)',
            "  - demo parser round 1: proof: the proof shows a traceback. Catch: judgment (reviews/parser/001.md)",
            "  - evidence: 2 review rounds in reviews/parser/, 1 defect report in defects/parser/, "
            "diff 5555555555..6666666666",
            "  - check failed 1x: check: python3 -m unittest",
            "  - agent coder c0ffee: tokens 114k (output 1.8k), time 0s",
        ])
        self.assertIn("\n- docs (Phase docs): passed, clean, 1 review round, first review passed, merge unknown, "
                      "time unknown, tokens unknown\n  - evidence: 1 review round in reviews/docs.md", md)


HASH_A, HASH_B = "a1b2c3d4e5f6", "0f9e8d7c6b5a"


def review_event(ts, verdict="pass", round_=1, version="2.24.0", config_hash=HASH_A, pid="a"):
    """A ledger `review` event; a None version or config_hash leaves the field out."""
    e = {"ts": ts, "event": "review", "phase": pid, "sha": "1" * 40, "verdict": verdict, "round": round_}
    e.update({k: v for k, v in (("version", version), ("config_hash", config_hash)) if v is not None})
    return e


class ReviewHealthTests(SignalsFixture):
    ledger = PhaseCostsTests.ledger
    rounds = EvidenceTests.rounds

    def make(self, name, phases=None, decisions=(), start=None, events=None,
             version="2.24.0", config_hash=HASH_A):
        """A nebula whose phases (id: verdicts of its review rounds) each have round files
        and a failed_reviews count to match. With `start`, its ledger starts then and holds
        a review event per round, a minute apart; `events` gives the ledger instead."""
        phases = {"a": ()} if phases is None else phases
        d = self.write_nebula([phase(pid) for pid in phases], name=name)
        (d / "nebula.md").write_text(NEBULA_MD + "".join(f"- {x}\n" for x in decisions))
        for pid, verdicts in phases.items():
            if verdicts:
                self.rounds(d, pid, *[PASSED_ROUND if v == "pass" else FAILED_ROUND for v in verdicts])
        (d / "state.json").write_text(json.dumps({"base": "main", "phases": {
            pid: {"status": "passed", "counts": {"failed_reviews": list(verdicts).count("fail")}}
            for pid, verdicts in phases.items()}}))
        if start is not None and events is None:
            at = ledger.parse_time(start)
            events = [{"ts": start, "event": "start", "phase": next(iter(phases))}]
            for pid, verdicts in phases.items():
                for number, verdict in enumerate(verdicts, 1):
                    at += datetime.timedelta(minutes=1)
                    events.append(review_event(at.strftime("%Y-%m-%dT%H:%M:%SZ"), verdict, number,
                                               version, config_hash, pid))
        if events is not None:
            self.ledger(d, events)
        return d

    def by_version(self, data):
        return [(v["version"], v["config_hash"], v["rounds"], v["passed"], v["first_reviews"],
                 v["first_passed"], v["skew"]) for v in data["totals"]["by_version"]]

    def outcome(self, data, lesson):
        return next(o for o in data["lesson_outcomes"] if o["id"] == lesson)

    def test_versions_are_grouped_apart_in_order_of_their_earliest_review(self):
        self.make("alpha", events=[
            review_event("not a time", version="0.9.0"),
            review_event("2026-12-05T10:00:00Z", version="2.25.0", config_hash=HASH_B),
            review_event("2026-12-05T10:00:00Z", version="2.26.0", config_hash=HASH_B),
            review_event("2026-12-04T10:00:00Z", "pass", 1),
            review_event("2026-12-04T10:30:00Z", "pass", 2),
            {**review_event(None, version="0.9.1"), "ts": 7},
            {"ts": "2026-12-01T00:00:00Z", "event": "check", "phase": "a", "version": "0.1.0", "ok": True}])
        self.make("beta", events=[review_event("2026-12-01T09:00:00+00:00", "fail", 1),
                                  review_event("2026-12-06T09:00:00Z", "pass", 2, version="0.9.0")])
        self.assertEqual(self.by_version(self.signals()), [
            ("2.24.0", HASH_A, 3, 2, 2, 1, None),
            ("2.25.0", HASH_B, 1, 1, 1, 1, None),
            ("2.26.0", HASH_B, 1, 1, 1, 1, None),
            ("0.9.0", HASH_A, 2, 2, 1, 1, None),
            ("0.9.1", HASH_A, 1, 1, 1, 1, None),
        ])

    def test_a_group_without_a_parsable_ts_comes_after_every_group_with_one(self):
        self.make("alpha", events=[review_event("2026-12-04T10:00:00", version="1.0.0"),
                                   review_event("2026-12-09T10:00:00Z", version="3.0.0")])
        self.make("beta", events=[{k: v for k, v in review_event("x", version="2.0.0").items() if k != "ts"},
                                  review_event("2026-12-04T10:00:00Z", version="1.0.0")])
        self.assertEqual([v["version"] for v in self.signals()["totals"]["by_version"]],
                         ["1.0.0", "3.0.0", "2.0.0"])

    def test_skew_needs_ten_rounds_and_more_than_eighty_percent_of_one_verdict(self):
        self.assertEqual((dream_signals.SKEW_MIN_ROUNDS, dream_signals.SKEW_SHARE), (10, 0.8))
        events = []
        for version, passes, fails in (("nine", 9, 0), ("pass", 9, 1), ("fail", 1, 9),
                                       ("eighty", 8, 2), ("eighty-fail", 2, 8)):
            verdicts = ["pass"] * passes + ["fail"] * fails
            events += [review_event(f"2026-12-04T10:{len(events):02d}:00Z", v, i, version)
                       for i, v in enumerate(verdicts, 1)]
        self.make("alpha", events=events)
        data = self.signals()
        self.assertEqual(self.by_version(data), [
            ("nine", HASH_A, 9, 9, 1, 1, None),
            ("pass", HASH_A, 10, 9, 1, 1, "pass"),
            ("fail", HASH_A, 10, 1, 1, 1, "fail"),
            ("eighty", HASH_A, 10, 8, 1, 1, None),
            ("eighty-fail", HASH_A, 10, 2, 1, 1, None),
        ])
        lines = self.ok("signals").splitlines()
        at = lines.index("Review health:")
        self.assertEqual(lines[at + 1:at + 6], [
            f"- nine {HASH_A}: 9 of 9 rounds passed, first review passed 1 of 1",
            f"- pass {HASH_A}: 9 of 10 rounds passed, first review passed 1 of 1, skew: pass",
            f"- fail {HASH_A}: 1 of 10 rounds passed, first review passed 1 of 1, skew: fail",
            f"- eighty {HASH_A}: 8 of 10 rounds passed, first review passed 1 of 1",
            f"- eighty-fail {HASH_A}: 2 of 10 rounds passed, first review passed 1 of 1",
        ])
        self.assertEqual(lines[at + 6], "")

    def test_a_missing_version_or_config_hash_groups_as_recorded_and_shows_unknown(self):
        self.make("alpha", events=[
            review_event("2026-12-04T10:00:00Z", "fail", 1, version="2.24.0", config_hash=None),
            review_event("2026-12-04T10:01:00Z", "pass", 2, version=None, config_hash=None),
            review_event("2026-12-04T10:02:00Z", "pass", 1),
            {**review_event("2026-12-04T10:03:00Z", "pass", 2), "config_hash": None},
            review_event("2026-12-04T10:04:00Z", "pass", 3, version=None, config_hash=HASH_B)])
        data = self.signals()
        self.assertEqual(self.by_version(data), [
            ("2.24.0", None, 2, 1, 1, 0, None),
            (None, None, 1, 1, 0, 0, None),
            ("2.24.0", HASH_A, 1, 1, 1, 1, None),
            (None, HASH_B, 1, 1, 0, 0, None),
        ])
        lines = self.ok("signals").splitlines()
        at = lines.index("Review health:")
        self.assertEqual(lines[at + 1:at + 5], [
            "- 2.24.0 unknown: 1 of 2 rounds passed, first review passed 0 of 1",
            "- unknown unknown: 1 of 1 rounds passed, first review passed 0 of 0",
            f"- 2.24.0 {HASH_A}: 1 of 1 rounds passed, first review passed 1 of 1",
            f"- unknown {HASH_B}: 1 of 1 rounds passed, first review passed 0 of 0",
        ])

    def test_started_is_the_earliest_parsable_ts_as_written(self):
        self.make("alpha", events=[{"ts": "2026-12-04T08:30:00Z", "event": "start", "phase": "a"},
                                   {"ts": "garbage", "event": "start", "phase": "a"},
                                   {"event": "start", "phase": "a"},
                                   {"ts": "2026-12-04T09:00:00+02:00", "event": "agent", "phase": "a"}])
        self.make("naive", events=[{"ts": "2026-12-04T08:00:00", "event": "start", "phase": "a"}])
        self.make("unlogged")
        data = self.signals()
        self.assertEqual({n["name"]: n["started"] for n in data["nebulas"]},
                         {"alpha": "2026-12-04T09:00:00+02:00", "naive": None, "unlogged": None})

    def test_applications_dated_or_not_each_id_once_and_near_misses_not_counted(self):
        self.make("alpha", decisions=[
            "2026-12-04: Applied lesson L1: the check uses tests/run.py.",
            "Applied lesson L1: again, for the proof.",
            "Applied lesson L10: one phase per file.",
            "Applied lesson W1 (watching: suite time): chained the phases.",
            "Applied watch W2: chained the phases.",
            "2026-12-04 (before run): Applied lesson L4: noted.",
            "Kept it small. Applied lesson L3: not at the start."])
        self.make("beta", decisions=["Applied lesson W3: noted.", "Applied lesson L2: noted."])
        data = self.signals()
        self.assertEqual([(o["id"], o["applied_in"]) for o in data["lesson_outcomes"]],
                         [("L1", ["alpha"]), ("L2", ["beta"]), ("L10", ["alpha"]), ("W3", ["beta"])])
        self.assertEqual(self.outcome(data, "L1")["applied"],
                         {"nebulas": 1, "phases_reviewed": 0, "first_review_passed": 0, "failed_reviews": 0})

    def test_not_applied_covers_nebulas_started_at_or_after_the_earliest_application(self):
        applied = ["Applied lesson L1: the check uses tests/run.py."]
        self.make("applier", {"a": ("pass",)}, applied, start="2026-12-04T10:00:00Z")
        self.make("late-applier", {"a": ("fail", "pass")}, ["2026-12-06: " + applied[0]],
                  start="2026-12-06T10:00:00Z")
        self.make("before", {"a": ("fail",)}, start="2026-12-03T10:00:00Z")
        self.make("same-time", {"a": ("pass",), "b": ()}, start="2026-12-04T10:00:00Z")
        self.make("after", {"a": ("fail", "fail", "pass")}, start="2026-12-05T10:00:00+01:00")
        self.make("no-ledger", {"a": ("pass",)})
        self.make("bad-ts", {"a": ("pass",)}, events=[{"ts": "2026-12-07", "event": "start", "phase": "a"}])
        data = self.signals()
        o = self.outcome(data, "L1")
        self.assertEqual(o["applied_in"], ["applier", "late-applier"])
        self.assertEqual(o["applied"], {"nebulas": 2, "phases_reviewed": 2, "first_review_passed": 1,
                                        "failed_reviews": 1})
        self.assertEqual(o["not_applied"], {"nebulas": 2, "phases_reviewed": 2, "first_review_passed": 1,
                                            "failed_reviews": 2})
        lines = self.ok("signals").splitlines()
        at = lines.index("Lesson outcomes:")
        self.assertEqual(lines[at + 1:at + 3], [
            "- L1 applied in applier, late-applier: first review passed 1 of 2 phases, 1 failed review; "
            "not applied (2 nebulas): first review passed 1 of 2 phases, 2 failed reviews", ""])

    def test_no_applying_nebula_with_a_start_leaves_the_not_applied_group_empty(self):
        self.make("applier", {"a": ("fail", "pass")}, ["Applied lesson W2: noted."])
        self.make("other", {"a": ("pass",)}, start="2026-12-04T10:00:00Z")
        data = self.signals()
        self.assertEqual(self.outcome(data, "W2"), {
            "id": "W2", "applied_in": ["applier"],
            "applied": {"nebulas": 1, "phases_reviewed": 1, "first_review_passed": 0, "failed_reviews": 1},
            "not_applied": {"nebulas": 0, "phases_reviewed": 0, "first_review_passed": 0, "failed_reviews": 0}})
        self.assertIn("\n- W2 applied in applier: first review passed 0 of 1 phase, 1 failed review; "
                      "not applied (0 nebulas): first review passed 0 of 0 phases, 0 failed reviews\n",
                      self.ok("signals"))

    def test_sections_are_left_out_when_empty(self):
        self.make("alpha", {"a": ("pass",)}, ["Applied watch W1: chained the phases."],
                  events=[{"ts": "2026-12-04T10:00:00Z", "event": "start", "phase": "a"}])
        data = self.signals()
        self.assertEqual((data["totals"]["by_version"], data["lesson_outcomes"]), ([], []))
        md = self.ok("signals")
        self.assertNotIn("Review health:", md)
        self.assertNotIn("Lesson outcomes:", md)
        self.assertIn("\n\nExtras: ledger.jsonl\n\n1 nebulas, 1 phases, ", md)

    def test_review_health_demo(self):
        lesson = "Applied lesson L1: full-suite checks use tests/run.py."
        self.make("cache-layer", {"store": ("pass",), "evict": ("fail", "pass"), "docs": ("pass",)},
                  ["2026-12-01: " + lesson], start="2026-12-01T09:00:00Z")
        self.make("cli-flags", {"parse": ("pass",), "help": ("pass",), "errors": ("pass",), "exit": ("pass",)},
                  start="2026-12-02T09:00:00Z")
        self.make("cli-docs", {"readme": ("pass",)}, [lesson], start="2026-12-03T09:00:00Z")
        self.make("sync-retry", {"queue": ("fail", "fail", "pass"), "backoff": ("fail", "pass")},
                  start="2026-12-05T09:00:00Z", version="2.25.0", config_hash=HASH_B)
        self.make("old-import", {"import": ("fail", "pass")}, ["Applied lesson L1 (tests): ran them."],
                  start="2026-11-20T09:00:00Z")
        data = self.signals()
        self.assertEqual(self.by_version(data), [
            ("2.24.0", HASH_A, 11, 9, 9, 7, "pass"),
            ("2.25.0", HASH_B, 5, 2, 2, 0, None),
        ])
        self.assertEqual(self.outcome(data, "L1")["applied_in"], ["cache-layer", "cli-docs"])
        lines = self.ok("signals").splitlines()
        shown = lines[lines.index("Review health:"):-2]
        print("\n" + "\n".join(shown))
        self.assertEqual(shown, [
            "Review health:",
            f"- 2.24.0 {HASH_A}: 9 of 11 rounds passed, first review passed 7 of 9, skew: pass",
            f"- 2.25.0 {HASH_B}: 2 of 5 rounds passed, first review passed 0 of 2",
            "",
            "Lesson outcomes:",
            "- L1 applied in cache-layer, cli-docs: first review passed 3 of 4 phases, 1 failed review; "
            "not applied (2 nebulas): first review passed 4 of 6 phases, 3 failed reviews",
        ])
        self.assertEqual(lines[-2], "")
        self.assertTrue(lines[-1].startswith("5 nebulas, 11 phases, "), lines[-1])


if __name__ == "__main__":
    unittest.main()
