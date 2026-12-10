"""Tests for scripts/quasar_core/ledger.py and the ledger events quasar.py records.

Run: python3 -m unittest -v tests/test_ledger.py (also picked up by discovery).
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_quasar import Fixture, ROOT, phase, sh  # noqa: E402

from quasar_core import ledger  # noqa: E402

COMMON = {"ts", "version", "config_hash", "phase", "event"}
FIELDS = {
    "start": {"spec_hash", "nebula_hash", "review_reset", "guidance_hash"},
    "check": {"sha", "ok", "failed", "seconds"},
    "review": {"sha", "verdict", "round"},
    "land": {"sha", "outcome"},
    "set": {"status", "note"},
    "agent": {"role", "agent_id", "transcript"},
}


class LedgerFixture(Fixture):
    """A Fixture whose Claude Code config folder is temporary too."""

    def setUp(self):
        super().setUp()
        self._claude = os.environ.get("CLAUDE_CONFIG_DIR")
        self.claude = Path(self.tmp.name) / "claude-config"
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.claude)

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

    def start(self, pid, name="demo"):
        return Path(json.loads(self.ok("start", name, pid))["worktree"])

    def events(self, neb_dir, kind=None):
        return [e for e in ledger.read_ledger(neb_dir) if kind is None or e["event"] == kind]

    def run_flow(self, name="demo", broken=False):
        """start, failing check, passing check, failing and passing review with --report,
        a land that is behind, rebase and check, and a land that passes. With `broken`,
        ledger.jsonl is a directory. Returns (nebula dir, [exit codes], [outputs])."""
        d = self.write_nebula([phase("a", checks=["test -f a.txt"], proof=["cat a.txt"]),
                               phase("b")], name=name)
        if broken:
            (d / "ledger.jsonl").mkdir()
        report = Path(self.tmp.name) / "report.md"
        report.write_text("a report\n")
        codes, outs = [], []

        def cli(*argv):
            code, out = self.run_cli(*argv)
            codes.append(code)
            outs.append(out)
            return out

        def worktree(out):   # start prints JSON; a ledger warning may follow it
            return Path(json.JSONDecoder().raw_decode(out)[0]["worktree"])

        wt = worktree(cli("start", name, "a"))
        self.commit_in(wt, "draft.txt")
        cli("check", name, "a")
        sha = self.commit_in(wt, "a.txt")
        cli("check", name, "a")
        cli("review", name, "a", sha, "fail", "--report", str(report))
        cli("review", name, "a", sha, "pass", "--report", str(report))
        wt_b = worktree(cli("start", name, "b"))
        sha_b = self.commit_in(wt_b, "b.txt")
        cli("check", name, "b")
        cli("review", name, "b", sha_b, "pass")
        cli("land", name, "b", sha_b)
        cli("land", name, "a", sha)
        sh("git", "rebase", "-q", f"quasar/{name}", cwd=wt)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=wt, capture_output=True,
                              text=True, check=True).stdout.strip()
        cli("check", name, "a")
        cli("land", name, "a", head)
        return d, codes, outs


class FlowTests(LedgerFixture):
    def test_run_commands_append_events_in_order_with_their_fields(self):
        d, codes, _ = self.run_flow()
        self.assertEqual(codes, [0, 1, 0, 0, 0, 0, 0, 0, 0, 3, 0, 0])
        events = self.events(d)
        for e in events:
            fields = COMMON | FIELDS[e["event"]]
            if e["event"] == "review" and e["round"] is not None:   # recorded with --report
                fields |= {"failed_done_when"}
                self.assertEqual(e["failed_done_when"], [])
            if e["event"] == "check" and e["ok"]:
                fields |= {"proof_hash"}
                self.assertRegex(e["proof_hash"], r"^[0-9a-f]{64}$")
            if e["event"] == "check" and e["ok"] and e["phase"] == "a":   # b has no phase checks
                fields |= {"passed_at_start"}
                self.assertEqual(e["passed_at_start"], [])
            self.assertEqual(set(e), fields, e)
            self.assertRegex(e["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertEqual(e["version"], ledger.plugin_version())
            self.assertEqual(e["config_hash"], ledger.config_hash())
        a = [(e["event"], e.get("ok", e.get("verdict", e.get("outcome"))), e.get("round"))
             for e in events if e["phase"] == "a"]
        self.assertEqual(a, [("start", None, None), ("check", False, None), ("check", True, None),
                             ("review", "fail", 1), ("review", "pass", 2), ("land", "behind", None),
                             ("check", True, None), ("land", "landed", None)])
        b = [(e["event"], e.get("round")) for e in events if e["phase"] == "b"]
        self.assertEqual(b, [("start", None), ("check", None), ("review", None), ("land", None)])
        start = events[0]
        state = json.loads((d / "state.json").read_text())
        self.assertEqual(start["spec_hash"], state["phases"]["a"]["spec_hash"])
        self.assertEqual(start["nebula_hash"], state["phases"]["a"]["nebula_hash"])
        self.assertIs(start["review_reset"], False)
        self.assertRegex(start["guidance_hash"], r"^[0-9a-f]{12}$")
        checks = self.events(d, "check")
        self.assertTrue(all(isinstance(c["seconds"], (int, float)) for c in checks))
        self.assertEqual(checks[0]["failed"], [{"scope": "check", "command": "test -f a.txt"}])
        self.assertEqual(checks[1]["failed"], [])
        for pid in ("a", "b"):
            last = next(e for e in reversed(checks) if e["phase"] == pid)
            proof = (d / "proofs" / f"{pid}.md").read_bytes()
            self.assertEqual(last["proof_hash"], hashlib.sha256(proof).hexdigest())
            self.assertEqual(last["proof_hash"], state["phases"][pid]["proof_hash"])
        lands = self.events(d, "land")
        self.assertEqual(lands[-1]["sha"], state["phases"]["a"]["commit"])

    def test_review_records_failed_done_when_from_the_report(self):
        d = self.write_nebula([phase("a")])
        wt = self.start("a")
        sha = self.commit_in(wt, "a.txt")
        self.ok("check", "demo", "a")
        numbered = Path(self.tmp.name) / "numbered.md"
        numbered.write_text("VERDICT: FAIL\nCriteria:\n- [PASS] D1 parsed: cli.py:12\n"
                            "- [FAIL] D4 stop rule: loop.py:30 sleeps 1s\n- [FAIL] D2 documented: no entry\n"
                            "- [fail] d4 stop rule again\nProof: PASS: shows it\nBlocking issues:\n- D2\n")
        unlabelled = Path(self.tmp.name) / "unlabelled.md"
        unlabelled.write_text("VERDICT: FAIL\nCriteria:\n- [FAIL] The flag is documented: no entry\n")
        self.ok("review", "demo", "a", sha, "fail", "--report", str(numbered))
        self.ok("review", "demo", "a", sha, "fail", "--report", str(unlabelled))
        self.ok("review", "demo", "a", sha, "fail")
        self.ok("review", "demo", "a", sha, "pass", "--report", str(numbered))
        reviews = self.events(d, "review")
        print("\n" + "\n".join(f"review round={e['round']} failed_done_when="
                               f"{json.dumps(e.get('failed_done_when', '(absent)'))}" for e in reviews), end="")
        self.assertEqual([e.get("failed_done_when", "absent") for e in reviews],
                         [[2, 4], [], "absent", []])
        self.assertEqual([e["round"] for e in reviews], [1, 2, None, 3])

    def test_set_records_status_and_note(self):
        d = self.write_nebula([phase("a")])
        self.ok("validate", "demo")
        self.ok("set", "demo", "a", "spec-defect", "--note", "criterion 2 contradicts 3")
        self.ok("set", "demo", "a", "pending")
        self.assertEqual([(e["status"], e["note"]) for e in self.events(d, "set")],
                         [("spec-defect", "criterion 2 contradicts 3"), ("pending", None)])

    def test_land_records_needs_review_and_passed_no_land(self):
        d = self.write_nebula([phase("a", lands="false")])
        wt = self.start("a")
        sha = self.commit_in(wt, "a.txt")
        self.ok("check", "demo", "a")
        self.ok("land", "demo", "a", sha, code=4)
        self.ok("review", "demo", "a", sha, "pass")
        self.ok("land", "demo", "a", sha)
        self.assertEqual([e["outcome"] for e in self.events(d, "land")],
                         ["needs-review", "passed-no-land"])

    def test_errors_record_nothing(self):
        d = self.write_nebula([phase("a")])
        wt = self.start("a")
        Path(wt, "README.md").write_text("dirty\n")
        self.ok("check", "demo", "a", code=1)                   # uncommitted changes
        self.ok("review", "demo", "a", "HEAD", "pass", code=1)  # not checked
        self.ok("land", "demo", "a", "HEAD", code=1)
        self.ok("start", "demo", "nope", code=1)
        self.assertEqual([e["event"] for e in self.events(d)], ["start"])


class FailedCommandTests(LedgerFixture):
    def check_failed(self, nebula_md_extra="", **kw):
        d = self.write_nebula([phase("a", **kw)])
        if nebula_md_extra:
            text = (d / "nebula.md").read_text()
            (d / "nebula.md").write_text(text.replace("checks:\n", nebula_md_extra + "checks:\n", 1))
        wt = self.start("a")
        self.commit_in(wt, "a.txt")
        self.ok("check", "demo", "a", code=1)
        [event] = self.events(d, "check")
        self.assertFalse(event["ok"])
        return event["failed"]

    def test_every_failing_check_is_named_with_its_scope(self):
        self.assertEqual(self.check_failed(checks=["false", "true", "exit 3"]),
                         [{"scope": "check", "command": "false"},
                          {"scope": "check", "command": "exit 3"}])

    def test_setup_failure(self):
        self.assertEqual(self.check_failed("setup:\n  - exit 2\n"),
                         [{"scope": "setup", "command": "exit 2"}])

    def test_proof_failures(self):
        self.assertEqual(self.check_failed(proof=["ls", "cat missing.txt"]),
                         [{"scope": "proof", "command": "cat missing.txt"}])

    def test_proof_that_changes_tracked_files(self):
        self.assertEqual(self.check_failed(proof=["echo changed > README.md"]),
                         [{"scope": "proof", "command": "(changed tracked files)"}])

    def test_proof_that_moves_the_checkout(self):
        self.assertEqual(self.check_failed(proof=["git checkout -q --detach HEAD~1"]),
                         [{"scope": "proof", "command": "(moved the checkout)"}])


class AgentTests(LedgerFixture):
    def transcript(self, agent_id, slug="-repo", session="s1"):
        path = self.claude / "projects" / slug / session / "subagents" / f"agent-{agent_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        return path

    def test_records_agents_and_finds_their_transcripts(self):
        d = self.write_nebula([phase("a")])
        path = self.transcript("abc123")
        out = self.ok("agent", "demo", "a", "coder", "abc123")
        self.assertIn("ok: coder abc123 recorded for a", out)
        self.assertIn(f"transcript: {path}", out)
        out = self.ok("agent", "demo", "-", "spec-reviewer", "zzz999")
        self.assertIn("ok: spec-reviewer zzz999 recorded for -", out)
        self.assertIn("transcript: not found yet", out)
        self.assertFalse((d / "state.json").exists())   # works while planning
        events = self.events(d, "agent")
        self.assertEqual([(e["phase"], e["role"], e["agent_id"], e["transcript"]) for e in events],
                         [("a", "coder", "abc123", str(path)),
                          ("-", "spec-reviewer", "zzz999", None)])
        for e in events:
            self.assertEqual(set(e), COMMON | FIELDS["agent"])

    def test_rejects_unknown_role_or_phase(self):
        d = self.write_nebula([phase("a")])
        code, out = self.run_cli("agent", "demo", "a", "planner", "abc")
        self.assertEqual(code, 1)
        self.assertIn("unknown role 'planner'", out)
        code, out = self.run_cli("agent", "demo", "nope", "coder", "abc")
        self.assertEqual(code, 1)
        self.assertIn("unknown phase 'nope'", out)
        self.assertEqual(self.run_cli("agent", "other", "-", "coder", "abc")[0], 1)
        self.assertEqual(ledger.read_ledger(d), [])

    def test_find_transcript_takes_the_newest(self):
        old = self.transcript("abc", session="s1")
        new = self.transcript("abc", slug="-other", session="s2")
        self.transcript("abcd")
        past = time.time() - 100
        os.utime(old, (past, past))
        self.assertEqual(ledger.find_transcript("abc"), new)
        self.assertIsNone(ledger.find_transcript("nothing"))

    def test_find_transcript_without_a_config_folder(self):
        self.assertFalse(self.claude.exists())
        self.assertIsNone(ledger.find_transcript("abc"))

    def test_audit_learning_find_transcript_looks_up_the_one_name(self):
        path = self.transcript("abc")
        self.transcript("abcd")
        patterns = []
        real = type(path).glob

        def glob(folder, pattern, **kwargs):
            patterns.append(pattern)
            return real(folder, pattern, **kwargs)

        with mock.patch.object(type(path), "glob", glob):
            self.assertEqual(ledger.find_transcript("abc"), path)
            for bad in ("a*", "ab?", "[a]bc", "abc]"):
                with self.subTest(agent_id=bad):
                    self.assertIsNone(ledger.find_transcript(bad))
        self.assertEqual(patterns, ["*/*/subagents/agent-abc.jsonl"])

    def test_audit_learning_transcript_and_guidance_errors_do_not_break_a_run(self):
        d = self.write_nebula([phase("a")])
        real_run = ledger.subprocess.run

        def run(argv, *args, **kwargs):
            if argv[:2] == ["git", "ls-files"]:
                raise PermissionError(13, "Permission denied")
            return real_run(argv, *args, **kwargs)

        with mock.patch.object(ledger.subprocess, "run", run):
            self.assertEqual(ledger.guidance_hash(self.repo), "")
            self.start("a")
        with mock.patch.object(ledger, "claude_config_dir", return_value=BrokenDir(self.claude)):
            self.claude.joinpath("projects").mkdir(parents=True)
            self.assertIsNone(ledger.find_transcript("abc"))
            out = self.ok("agent", "demo", "a", "coder", "abc")
        self.assertIn("transcript: not found yet", out)
        self.assertEqual(self.events(d, "start")[0]["guidance_hash"], "")
        self.assertIsNone(self.events(d, "agent")[0]["transcript"])
        self.assertEqual(ledger.guidance_hash(self.repo / "gone"), "")


class BrokenDir(type(Path())):
    """A folder whose glob fails as an unreadable folder can."""

    def glob(self, pattern, **kwargs):
        raise PermissionError(13, "Permission denied", str(self))


class BrokenLedgerTests(LedgerFixture):
    def test_commands_exit_as_before_and_warn_when_the_ledger_cannot_be_written(self):
        _, expected, outs = self.run_flow("good")
        d, codes, broken = self.run_flow("bad", broken=True)
        self.assertEqual(codes, expected)
        self.assertTrue((d / "ledger.jsonl").is_dir())
        for out, before in zip(broken, outs):
            self.assertIn("warning: ledger: ", out)
            lines = [l for l in out.splitlines() if not l.startswith("warning: ledger: ")]
            self.assertEqual(len(lines), len(before.splitlines()))
        self.assertEqual(json.loads((d / "state.json").read_text())["phases"]["a"]["status"], "passed")
        code, out = self.run_cli("agent", "bad", "a", "coder", "abc")
        self.assertEqual(code, 0)
        self.assertIn("warning: ledger: ", out)


class LedgerFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_ledger_skips_bad_lines_and_missing_file(self):
        self.assertEqual(ledger.read_ledger(self.dir), [])
        ledger.record(self.dir, {"event": "set", "phase": "a", "status": "pending", "note": None})
        with open(self.dir / "ledger.jsonl", "a") as f:
            f.write("not json\n[1, 2]\n\n{\"event\": \"x\"}\n")
        events = ledger.read_ledger(self.dir)
        self.assertEqual([e["event"] for e in events], ["set", "x"])

    def test_record_never_raises(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            ledger.record(self.dir / "gone", {"event": "set"})   # folder doesn't exist
            ledger.record(self.dir, {"event": "set", "bad": object()})
        self.assertEqual(err.getvalue().count("warning: ledger: "), 2)
        self.assertEqual(ledger.read_ledger(self.dir), [])

    def test_config_hash_follows_the_prompt_files(self):
        copy = self.dir / "plugin"
        for part in ("agents", "skills", ".claude-plugin"):
            shutil.copytree(ROOT / part, copy / part)
        self.assertEqual(ledger.config_hash(copy), ledger.config_hash())
        self.assertRegex(ledger.config_hash(copy), r"^[0-9a-f]{12}$")
        self.assertEqual(ledger.plugin_version(copy), ledger.plugin_version())
        before = ledger.config_hash(copy)
        with open(copy / "agents" / "coder.md", "a") as f:
            f.write("\nOne more rule.\n")
        changed = ledger.config_hash(copy)
        self.assertNotEqual(changed, before)
        (copy / "skills" / "run" / "SKILL.md").rename(copy / "skills" / "run" / "OTHER.md")
        self.assertNotEqual(ledger.config_hash(copy), changed)
        self.assertEqual(ledger.config_hash(ROOT), ledger.config_hash())
        shutil.rmtree(copy / "skills")
        shutil.rmtree(copy / "agents")
        self.assertEqual(ledger.config_hash(copy), ledger.config_hash(self.dir / "empty"))

    def test_guidance_hash_follows_tracked_guidance_files(self):
        repo = self.dir / "repo"
        repo.mkdir()
        sh("git", "init", "-q", cwd=repo)
        (repo / "src.py").write_text("x = 1\n")
        sh("git", "add", ".", cwd=repo)
        empty = ledger.guidance_hash(repo)
        self.assertRegex(empty, r"^[0-9a-f]{12}$")
        (repo / "CLAUDE.md").write_text("Be brief.\n")
        self.assertEqual(ledger.guidance_hash(repo), empty)   # untracked doesn't count
        sh("git", "add", "CLAUDE.md", cwd=repo)
        with_claude = ledger.guidance_hash(repo)
        self.assertNotEqual(with_claude, empty)
        (repo / ".claude" / "skills" / "x").mkdir(parents=True)
        (repo / ".claude" / "skills" / "x" / "SKILL.md").write_text("skill\n")
        sh("git", "add", ".", cwd=repo)
        self.assertNotEqual(ledger.guidance_hash(repo), with_claude)


if __name__ == "__main__":
    unittest.main()
