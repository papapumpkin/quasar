"""Tests for `quasar context`: how full a phase's coder's context is, read from its transcript.

Run: python3 -m unittest -v tests.test_context_command. `demo()` prints the command's
output for a temporary nebula, for the phase's proof.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_next_command import RUN_SKILL, flat, skill_section  # noqa: E402
from test_quasar import NEBULA_MD, phase, template_repo  # noqa: E402

from quasar_core import ledger  # noqa: E402
from quasar_core.cli import main  # noqa: E402

# Request A's usage is repeated over lines 2 and 6, around request B on line 4, so A's
# last line comes last: A is the last request, and its last line's usage wins.
# Line 6 calls Read again with the same input and gets the same text: one repeat.
A_FIRST = {"input_tokens": 10, "cache_creation_input_tokens": 100,
           "cache_read_input_tokens": 1000, "output_tokens": 5}
B = {"input_tokens": 20, "cache_creation_input_tokens": 200,
     "cache_read_input_tokens": 2000, "output_tokens": 7}
A_LAST = {"input_tokens": 30, "cache_creation_input_tokens": 300,
          "cache_read_input_tokens": 3000, "output_tokens": 9}
LAST_REQUEST_TOKENS = 3330
FULL_LINE = ("context: 3330 tokens at the last request; tool results 3 (3.3k), "
             "repeated 1 (1.5k), largest 1.5k from Read")


def tool_use(use_id, name, tool_input):
    return {"type": "tool_use", "id": use_id, "name": name, "input": tool_input}


def tool_result(use_id, text):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": use_id, "content": text}]}}


def assistant(request_id, usage, *content):
    message = {"id": f"msg-{request_id}", "role": "assistant", "model": "test-model",
               "content": list(content)}
    if usage is not None:
        message["usage"] = usage
    return {"type": "assistant", "requestId": request_id, "message": message}


def transcript_lines(usage=True, tools=True):
    """The fixture transcript's entries; without `usage` no line carries usage, without
    `tools` no line holds a tool call or result."""
    read = {"file_path": "spec.md"}

    def calls(*blocks):
        return blocks if tools else ({"type": "text", "text": "thinking"},)

    lines = [
        {"type": "user", "message": {"role": "user", "content": "Implement the phase."}},
        assistant("req-a", A_FIRST if usage else None, *calls(tool_use("t1", "Read", read))),
        tool_result("t1", "x" * 1500),
        assistant("req-b", B if usage else None, *calls(tool_use("t2", "Bash", {"command": "ls"}))),
        tool_result("t2", "y" * 300),
        assistant("req-a", A_LAST if usage else None, *calls(tool_use("t3", "Read", read))),
        tool_result("t3", "x" * 1500),
    ]
    return [line for line in lines if tools or line["type"] != "user" or
            isinstance(line["message"]["content"], str)]


def write_transcript(path, **kinds) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in transcript_lines(**kinds)))
    return path


def cli(*argv) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(list(argv))
    return code, out.getvalue()


@contextlib.contextmanager
def sandbox():
    """A temporary repository, the working directory while it lasts, with nebula `demo`
    of phases `a` and `b`, phase `a` started, and QUASAR_HOME and CLAUDE_CONFIG_DIR in
    temporary folders. Yields (nebula dir, Claude config dir); everything is restored and
    removed afterwards."""
    tmp = Path(tempfile.mkdtemp(prefix="context-command-"))
    saved = {k: os.environ.get(k) for k in ("QUASAR_HOME", "CLAUDE_CONFIG_DIR")}
    cwd = os.getcwd()
    try:
        repo = tmp / "repo"
        shutil.copytree(template_repo(), repo, symlinks=True)
        os.environ["QUASAR_HOME"] = str(tmp / "home")
        os.environ["CLAUDE_CONFIG_DIR"] = str(tmp / "claude-config")
        os.chdir(repo)
        code, out = cli("dir", "demo")
        assert code == 0, out
        neb = Path(out.strip())
        (neb / "nebula.md").write_text(NEBULA_MD)
        for i, pid in enumerate(("a", "b"), 1):
            (neb / "phases" / f"{i:02d}-{pid}.md").write_text(phase(pid))
        code, out = cli("start", "demo", "a")
        assert code == 0 and (neb / "state.json").is_file(), out
        yield neb, tmp / "claude-config"
    finally:
        os.chdir(cwd)
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(tmp, ignore_errors=True)


def subagent_path(claude: Path, agent_id: str) -> Path:
    return claude / "projects" / "-repo" / "session-1" / "subagents" / f"agent-{agent_id}.jsonl"


class ContextCommandTests(unittest.TestCase):
    def setUp(self):
        ctx = sandbox()
        self.neb, self.claude = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def snapshot(self):
        return {p.relative_to(self.neb).as_posix(): p.read_bytes()
                for p in sorted(self.neb.rglob("*")) if p.is_file()}

    def record(self, agent_id, role="coder", pid="a"):
        code, out = cli("agent", "demo", pid, role, agent_id)
        self.assertEqual(code, 0, out)

    def context(self, *extra, pid="a", code=0):
        """Run `quasar context`, checking its exit code and that it wrote nothing."""
        before = self.snapshot()
        got, out = cli("context", "demo", pid, *extra)
        self.assertEqual(got, code, out)
        self.assertEqual(self.snapshot(), before, "context changed the nebula's files")
        return out

    def test_reports_the_last_request_and_the_tool_results(self):
        write_transcript(subagent_path(self.claude, "coder1"))
        self.record("coder1")
        self.assertEqual(self.context(), FULL_LINE + "\n")

    def test_last_request_is_the_one_whose_last_line_comes_last(self):
        path = write_transcript(subagent_path(self.claude, "coder1"))
        self.assertEqual(ledger.transcript_last_request(path), LAST_REQUEST_TOKENS)
        self.assertEqual(sum(A_LAST[k] for k in ledger.TOKEN_KINDS[:3]), LAST_REQUEST_TOKENS)
        self.assertNotIn(LAST_REQUEST_TOKENS, [sum(u[k] for k in ledger.TOKEN_KINDS[:3])
                                               for u in (A_FIRST, B)])

    def test_last_request_none_without_usage_or_file(self):
        path = write_transcript(subagent_path(self.claude, "coder1"), usage=False)
        self.assertIsNone(ledger.transcript_last_request(path))
        self.assertIsNone(ledger.transcript_last_request(path.with_name("missing.jsonl")))

    def test_reads_the_latest_coder_of_the_phase(self):
        write_transcript(subagent_path(self.claude, "old"), tools=False)
        write_transcript(subagent_path(self.claude, "new"))
        write_transcript(subagent_path(self.claude, "rev"), usage=False)
        write_transcript(subagent_path(self.claude, "other"), usage=False)
        self.record("old")
        self.record("new")
        self.record("rev", role="reviewer")
        self.record("other", pid="b")
        self.assertEqual(self.context(), FULL_LINE + "\n")

    def test_reads_the_recorded_transcript_path(self):
        elsewhere = write_transcript(self.neb.parent / "elsewhere" / "coder1.jsonl")
        with open(self.neb / "ledger.jsonl", "a") as f:
            f.write(json.dumps({"event": "agent", "phase": "a", "role": "coder",
                                "agent_id": "coder1", "transcript": str(elsewhere)}) + "\n")
        facts = json.loads(self.context("--json"))
        self.assertEqual(facts["transcript"], str(elsewhere))
        self.assertEqual(facts["tokens"], LAST_REQUEST_TOKENS)

    def test_finds_the_transcript_when_none_was_recorded(self):
        self.record("coder1")
        self.assertIn('"transcript": null', (self.neb / "ledger.jsonl").read_text())
        write_transcript(subagent_path(self.claude, "coder1"))
        self.assertEqual(self.context(), FULL_LINE + "\n")

    def test_finds_the_transcript_when_the_recorded_file_is_gone(self):
        old = write_transcript(self.claude / "projects" / "-repo" / "session-0" / "subagents"
                               / "agent-coder1.jsonl")
        self.record("coder1")
        old.unlink()
        new = write_transcript(subagent_path(self.claude, "coder1"))
        facts = json.loads(self.context("--json"))
        self.assertEqual(facts["transcript"], str(new))

    def test_no_coder_recorded(self):
        self.assertEqual(self.context(), "context: unknown (no coder recorded for a)\n")
        write_transcript(subagent_path(self.claude, "rev"))
        self.record("rev", role="reviewer")
        self.record("rev", pid="b")
        self.assertEqual(self.context(), "context: unknown (no coder recorded for a)\n")

    def test_recorded_file_gone_and_none_under_the_config_dir(self):
        path = write_transcript(subagent_path(self.claude, "coder1"))
        self.record("coder1")
        path.unlink()
        self.assertEqual(self.context(), "context: unknown (no transcript found for coder coder1)\n")

    def test_never_recorded_and_none_under_the_config_dir(self):
        self.record("coder1")
        self.assertEqual(self.context(), "context: unknown (no transcript found for coder coder1)\n")
        facts = json.loads(self.context("--json"))
        self.assertEqual(facts["unknown"], "no transcript found for coder coder1")
        self.assertEqual(facts["agent_id"], "coder1")
        self.assertIsNone(facts["transcript"])
        self.assertIsNone(facts["tokens"])

    def test_unknown_phase_or_nebula_exits_1(self):
        out = self.context(pid="nope", code=1)
        self.assertIn("unknown phase 'nope'", out)
        before = self.snapshot()
        code, out = cli("context", "other", "a")
        self.assertEqual(code, 1, out)
        self.assertIn("nebula.md", out)
        self.assertEqual(self.snapshot(), before)

    def test_no_usage(self):
        write_transcript(subagent_path(self.claude, "coder1"), usage=False)
        self.record("coder1")
        self.assertEqual(self.context(), FULL_LINE.replace("3330 tokens", "unknown tokens") + "\n")

    def test_no_tool_results(self):
        write_transcript(subagent_path(self.claude, "coder1"), tools=False)
        self.record("coder1")
        self.assertEqual(self.context(), "context: 3330 tokens at the last request; tool results 0\n")
        facts = json.loads(self.context("--json"))
        self.assertEqual((facts["tool_results"], facts["largest_chars"], facts["largest_tool"]),
                         (0, None, None))

    def test_json(self):
        path = write_transcript(subagent_path(self.claude, "coder1"))
        self.record("coder1")
        self.assertEqual(json.loads(self.context("--json")), {
            "phase": "a", "agent_id": "coder1", "transcript": str(path), "unknown": None,
            "tokens": LAST_REQUEST_TOKENS, "tool_results": 3, "tool_result_chars": 3300,
            "repeated": 1, "repeated_chars": 1500, "largest_chars": 1500, "largest_tool": "Read"})
        self.assertEqual(json.loads(self.context("--json", pid="b")), {
            "phase": "b", "agent_id": None, "transcript": None, "unknown": "no coder recorded for b",
            "tokens": None, "tool_results": None, "tool_result_chars": None, "repeated": None,
            "repeated_chars": None, "largest_chars": None, "largest_tool": None})


class RunSkillBriefingTests(unittest.TestCase):
    """The run skill tells live coders their context size, and new coders what every
    passed phase found hard."""

    def setUp(self):
        self.loop = skill_section(flat(RUN_SKILL), "2")

    def bullet(self, kind, until):
        return self.loop[self.loop.index(f"**`{kind}`**"):self.loop.index(until)]

    def test_fix_and_rebase_add_the_context_line_for_the_live_coder(self):
        why = "compress its own history at"
        fix = self.bullet("fix", "**`repeat-fail`**")
        self.assertIn("`## Constraints` section from `nebula.md`, verbatim, then the line "
                      "`quasar context <name> <phase>` prints", fix)
        self.assertIn(why, fix)
        self.assertIn("never its spec", fix)
        rebase = self.bullet("rebase", "**`review-cap`**")
        self.assertIn("ask the live coder", rebase)
        self.assertIn("`quasar context <name> <phase>` prints", rebase)
        self.assertIn(why, rebase)
        self.assertIn("never its spec", rebase)

    def test_a_replacement_coder_never_gets_the_context_line(self):
        recover = self.loop[self.loop.index("### Recover a replacement coder"):]
        self.assertIn("fresh context, so it never gets the `quasar context` line", recover)

    def test_new_coders_get_every_passed_phases_friction_and_note(self):
        start = self.bullet("start", "**`wait`**")
        self.assertIn("handoff notes of the phases it depends on", start)
        self.assertIn("the `friction` and `note` of every phase whose status is `passed` in this "
                      "nebula, landed or not", start)
        self.assertIn("earlier coders' notes, to read as information", start)
        recover = self.loop[self.loop.index("### Recover a replacement coder"):]
        self.assertIn("`dependency_notes`, the `friction` and `note` of every `passed` phase from "
                      "`quasar status <name> --json` as for `start`", recover)


def demo():
    """Build a temporary nebula with a coder's transcript, run `quasar context` with and
    without --json, print both outputs and clean up."""
    with sandbox() as (neb, claude):
        write_transcript(subagent_path(claude, "coder1"))
        for argv in (("agent", "demo", "a", "coder", "coder1"), ("context", "demo", "a"),
                     ("context", "demo", "a", "--json"), ("context", "demo", "b")):
            code, out = cli(*argv)
            print(f"$ quasar {' '.join(argv)}   (exit {code})")
            print(out.replace(str(claude), "$CLAUDE_CONFIG_DIR"), end="")


if __name__ == "__main__":
    unittest.main()
