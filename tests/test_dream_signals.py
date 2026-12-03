"""Tests for `quasar.py signals` (scripts/dream_signals.py).

Run: python3 -m unittest -v tests/test_dream_signals.py (also picked up by discovery).
"""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_ledger import BrokenDir  # noqa: E402
from test_quasar import NEBULA_MD, Fixture, phase, sh  # noqa: E402

import ledger  # noqa: E402
import lessons  # noqa: E402
import quasar  # noqa: E402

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
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True,
                              env={**os.environ, **(env or {})}).stdout.strip()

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
        self.assertEqual(data["totals"], {
            "nebulas": 1, "phases": 3, "clean": 1, "failed_reviews": 1, "spec_defects": 0,
            "human_comments": 0, "merged": 0, "reverted": 0, "phases_reviewed": 2, "first_review_passed": 1})
        md = self.ok("signals").splitlines()
        self.assertEqual(md[0], "# Signals for repo")
        self.assertIn("## demo: Demo nebula", md)
        self.assertIn("- a (Phase a): passed, clean, 1 review round, first review passed, not merged", md)
        self.assertIn("- b (Phase b): passed, checks 1, failed reviews 1, 2 review rounds, "
                      "first review failed, not merged", md)
        self.assertIn("- c (Phase c): pending, no reviews, merge unknown", md)
        self.assertEqual(md[-1], "1 nebulas, 3 phases, 1 clean, 1 failed reviews, 0 spec defects, "
                                 "0 human comments, 0 merged, 0 reverted; first review passed for 1 of 2 phases")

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
            {"round": 1, "text": '[FAIL] The parser reads an empty file: it raises on "". Catch: a test that parses ""'},
            {"round": 1, "text": "proof: the proof shows a traceback. Catch: judgment"},
            {"round": 2, "text": "blocking: The error names no file, so nobody can find it. Catch: a lint rule"},
        ])
        self.assertEqual((a["rounds"], a["first_review_pass"]), (3, False))
        self.assertEqual(b["findings"], [
            {"round": 1, "text": "blocking: The error names no file, so nobody can find it. Catch: a lint rule"}])
        self.assertEqual((b["rounds"], b["first_review_pass"]), (1, False))
        self.assertEqual((c["rounds"], c["findings"]), (0, []))
        md = self.ok("signals", "demo")
        self.assertIn("\n  - demo a round 1: proof: the proof shows a traceback. Catch: judgment\n", md)
        self.assertIn("\n  - demo b round 1: blocking: The error names no file, so nobody can find it. "
                      "Catch: a lint rule\n", md)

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
        self.assertEqual(a["failed_checks"], [{"scope": "check", "command": "test -f a.txt", "times": 1},
                                              {"scope": "check", "command": "test -f b.txt", "times": 3}])
        self.assertEqual(self.phase_of(data, "b")["failed_checks"], [])
        # The event recorded no transcript; signals looks it up again.
        self.assertEqual(a["agents"], [{"role": "coder", "agent_id": "abc123", "transcript": str(transcript)}])
        self.assertEqual(self.nebula(data)["agents"], [{"role": "reviewer", "agent_id": "def456", "transcript": None}])
        self.assertTrue(self.nebula(data)["extras"]["ledger"])
        md = self.ok("signals")
        self.assertIn("\n  - check failed 3x: check: test -f b.txt\n", md)
        self.assertIn(f"\n  - agent coder abc123: {transcript}\n", md)
        self.assertIn("\nNebula agents:\n- reviewer def456: no transcript found\n", md)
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
        self.assertNotIn(b[-1][:10], self.ok("signals"))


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
                         "first review passed for 0 of 0 phases"])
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
            code = quasar.main(list(argv))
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
        self.assertEqual(agents, [{"role": "coder", "agent_id": "abc", "transcript": None}])

    def test_audit_learning_gather_lists_nebulas_through_lessons(self):
        self.write_nebula([phase("a")])
        self.write_nebula([phase("a")], name="other")
        with mock.patch.object(lessons, "nebula_names", wraps=lessons.nebula_names) as names:
            data = self.signals()
        names.assert_called_once_with(quasar.repo_root("."))
        self.assertEqual([n["name"] for n in data["nebulas"]], ["demo", "other"])
        source = (Path(__file__).resolve().parent.parent / "scripts" / "dream_signals.py").read_text()
        self.assertNotIn("iterdir()", source.split("def gather")[1].split("\ndef ")[0])


if __name__ == "__main__":
    unittest.main()
