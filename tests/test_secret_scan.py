"""`quasar check` keeps likely secrets out of proofs, redacts them in failure tails and
lists the ones the phase's diff adds. Sample secrets are joined from pieces at run time,
so neither this file nor a command's text matches a kind.

Run: python3 -m unittest -v tests.test_secret_scan
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_quasar import Fixture, sh  # noqa: E402

from quasar_core import core  # noqa: E402
from quasar_core import judge  # noqa: E402  (test_quasar puts scripts/ on sys.path)
from quasar_core import nebula_store  # noqa: E402
from quasar_core import proof_runs  # noqa: E402
from quasar_core import sbx_pilot  # noqa: E402
import test_sbx  # noqa: E402
from test_phase_start import commit_on_main  # noqa: E402

QUASAR = Path(__file__).resolve().parent.parent / "scripts" / "quasar.py"
DIFF_HEADING = "## Likely secrets in the diff"
START_HEADING = "## Phase checks at the start commit"
# Print an AWS access key; the quotes split it, so the command's own text matches no kind.
PRINT_AWS = "printf 'key: AK''IA%s\\n' ABCDEFGHIJKLMNOP"
PRINT_SLACK = "printf 'token: xo''xb-%s\\n' 1234567890abcdef"


def aws():
    return "AK" + "IA" + "ABCDEFGHIJKLMNOP"


def github():
    return "gh" + "p_" + "a1B2" * 9


def github_pat():
    return "github" + "_pat_" + "x" * 40


def anthropic():
    return "sk" + "-ant-" + "api03-" + "a" * 30


def openai():
    return "sk" + "-proj-" + "b" * 30


def slack():
    return "xo" + "xb-" + "1234567890-abcdef"


def slack_tail():
    return "xo" + "xb-" + "1234567890abcdef"


def private_key(middle="RSA "):
    return "-----BEGIN " + middle + "PRIVATE" + " KEY-----"


SAMPLES = {"aws-access-key": aws, "github-token": github, "anthropic-key": anthropic,
           "openai-key": openai, "slack-token": slack, "private-key": private_key}


def item(command):
    return "  - '" + command.replace("'", "''") + "'"


def phase_file(pid, checks, proof, labels=()):
    lines = ["---", f"id: {pid}", f"title: Phase {pid}", "depends_on: []", "checks:",
             *map(item, checks), *([f"proof_labels: [{', '.join(labels)}]"] if labels else []),
             "proof:", *map(item, proof), "---",
             "## Goal", f"Do {pid}.", "", "## Done when", "- it works", ""]
    return "\n".join(lines)


def proof_text(*commands):
    """A proof in run_proof's format, from (command, output lines) pairs."""
    parts = ["# Proof: Phase p", "", f"Commit: `{'a' * 40}`", ""]
    for command, lines in commands:
        parts += [f"## `{command}`", "", "exit 0", "", "````text", *lines, "````", ""]
    return "\n".join(parts)


def added_file_diff(path, lines):
    return "\n".join([f"diff --git a/{path} b/{path}", "new file mode 100644", "index 0000000..1111111",
                      "--- /dev/null", f"+++ b/{path}", f"@@ -0,0 +1,{len(lines)} @@",
                      *(f"+{line}" for line in lines), ""])


def section(text, heading):
    """The proof's section under `heading`, up to the next `## ` heading."""
    after = text.split(f"\n{heading}\n", 1)[1]
    return after.split("\n## ", 1)[0].strip("\n").splitlines()


class Kinds(unittest.TestCase):
    def test_each_kind_matches_and_is_redacted(self):
        for kind, sample in SAMPLES.items():
            with self.subTest(kind):
                line = f"value: {sample()} end"
                self.assertEqual(proof_runs.secret_kinds(line), [kind])
                self.assertEqual(proof_runs.redact_secrets(line), f"value: [redacted {kind}] end")
        self.assertEqual(proof_runs.secret_kinds(github_pat()), ["github-token"])
        self.assertEqual(proof_runs.secret_kinds(slack_tail()), ["slack-token"])
        for middle in ("", "EC ", "DSA ", "OPENSSH ", "ENCRYPTED "):
            self.assertEqual(proof_runs.secret_kinds(private_key(middle)), ["private-key"], middle)

    def test_a_line_with_two_kinds_lists_both(self):
        line = f"{slack()} and {aws()}"
        self.assertEqual(proof_runs.secret_kinds(line), ["aws-access-key", "slack-token"])
        proof = proof_text(("cmd", ["first", line]))
        self.assertEqual(proof_runs.proof_secrets(proof), [("cmd", "aws-access-key, slack-token")])

    def test_near_misses_do_not_match(self):
        for line in ("disk-usage-monitoring-dashboard", "task" + "-" + "a" * 20,
                     "AK" + "IA" + "A" * 15, "AK" + "IA" + "A" * 17, "X" + aws(),
                     "-----BEGIN " + "PUBLIC KEY-----", "my" + openai(), "sk" + "-short",
                     "gh" + "p_" + "a" * 29, "xo" + "xb-" + "short"):
            with self.subTest(line):
                self.assertEqual(proof_runs.secret_kinds(line), [])
                self.assertEqual(proof_runs.redact_secrets(line), line)

    def test_a_secret_in_a_heading_but_not_the_output_does_not_match(self):
        proof = proof_text((f"echo ok # {aws()}", ["ok"]), ("true", []))
        self.assertEqual(proof_runs.proof_secrets(proof), [])
        proof = proof_text(("cmd", [f"printed {anthropic()}"]))
        self.assertEqual(proof_runs.proof_secrets(proof), [("cmd", "anthropic-key")])


class DiffSection(unittest.TestCase):
    def section_for(self, diff):
        with mock.patch.object(proof_runs, "phase_diff", return_value=(diff, "")):
            return proof_runs.diff_secrets_section(None, "a" * 40)

    def test_more_than_fifty_matching_lines_are_capped(self):
        text = self.section_for(added_file_diff("keys.txt", [f"key {n}: {openai()}" for n in range(53)]))
        lines = text.strip("\n").splitlines()
        self.assertEqual(lines[0], DIFF_HEADING)
        self.assertEqual(lines[2:4], ["- `keys.txt:1` openai-key", "- `keys.txt:2` openai-key"])
        self.assertEqual(lines[51], "- `keys.txt:50` openai-key")
        self.assertEqual(lines[52:], ["- ... and 3 more"])
        self.assertNotIn(openai(), text)

    def test_a_file_name_with_a_space_is_listed_without_gits_tab(self):
        diff = added_file_diff("my keys.txt", ["plain", aws()]).replace(
            "+++ b/my keys.txt\n", "+++ b/my keys.txt\t\n")
        self.assertEqual(proof_runs.diff_secrets(diff), ["- `my keys.txt:2` aws-access-key"])

    def test_an_unreadable_diff_says_why(self):
        error = core.QuasarError("git diff failed:\nfatal: bad object")
        with mock.patch.object(proof_runs, "phase_diff", side_effect=error):
            text = proof_runs.diff_secrets_section(None, "a" * 40)
        self.assertEqual(text, f"\n{DIFF_HEADING}\n\n"
                               "Could not read the phase's diff: git diff failed: fatal: bad object\n")

    def test_parse_proof_is_unchanged_by_the_section(self):
        proof = proof_text(("echo one", ["one"]), ("echo two", ["two", "## `not a heading`"]))
        listed = self.section_for(added_file_diff("k.txt", [aws(), "plain"]))
        self.assertIn("- `k.txt:1` aws-access-key", listed)
        self.assertEqual(judge.parse_proof(proof + listed), judge.parse_proof(proof))
        self.assertEqual(len(judge.parse_proof(proof)[1]), 2)


class Default(Fixture):
    """The default runtime: commands run in a clean checkout on the host."""

    def setUp(self):
        super().setUp()
        self.start_sha = commit_on_main(self.repo, {"data.txt": "".join(f"line {n}\n" for n in range(1, 11))})

    def plan(self, proof, checks=()):
        self.directory = self.write_nebula([phase_file("p", list(checks), list(proof))])

    def check(self):
        return self.run_cli("check", "demo", "p")

    def proof(self):
        return (self.directory / "proofs" / "p.md").read_text()

    def last_check_event(self):
        events = [json.loads(line) for line in (self.directory / "ledger.jsonl").read_text().splitlines()]
        return [e for e in events if e["event"] == "check"][-1]

    def test_a_passing_proof_that_prints_a_secret_is_refused_without_the_value(self):
        self.plan([PRINT_AWS, "echo clean"], checks=["test -f data.txt"])
        self.commit_in(self.start("p")["worktree"], "new.txt")
        with mock.patch.object(proof_runs, "checks_at_start", wraps=proof_runs.checks_at_start) as at_start:
            code, output = self.check()
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertIn(f"FAIL [proof] {PRINT_AWS} printed a likely secret (aws-access-key)", output)
        self.assertNotIn("ok: all checks pass", output)
        at_start.assert_not_called()
        self.assertFalse((self.directory / "proofs" / "p.md").exists())
        event = self.last_check_event()
        self.assertFalse(event["ok"])
        self.assertEqual(event["failed"], [{"scope": "proof", "command": PRINT_AWS}])
        for text in (output, (self.directory / "ledger.jsonl").read_text(),
                     (self.directory / "state.json").read_text()):
            self.assertNotIn(aws(), text)
        self.assertNotIn("checked_sha", self.phase_state(self.directory, "p"))

    def test_two_commands_printing_secrets_give_two_entries(self):
        self.plan([PRINT_AWS, "echo clean", PRINT_SLACK])
        self.commit_in(self.start("p")["worktree"], "new.txt")
        code, output = self.check()
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertEqual(self.last_check_event()["failed"], [{"scope": "proof", "command": PRINT_AWS},
                                                            {"scope": "proof", "command": PRINT_SLACK}])
        self.assertIn(f"FAIL [proof] {PRINT_SLACK} printed a likely secret (slack-token)", output)
        self.assertNotIn(slack_tail(), output)

    def failing_output(self, scope):
        """What `check` prints when a setup, check or proof command prints secrets and fails."""
        command = f"echo {aws()} >/dev/null; {PRINT_SLACK}; exit 3"
        self.plan([command] if scope == "proof" else ["true"], checks=[command] if scope == "phase" else [])
        if scope == "setup":
            (self.directory / "nebula.md").write_text(
                f"---\ntitle: Demo\nsetup:\n{item(command)}\n---\n## Goal\nDemo.\n")
        self.commit_in(self.start("p")["worktree"], "new.txt")
        code, output = self.check()
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertNotIn(aws(), output)
        self.assertNotIn(slack_tail(), output)
        return output

    def assert_redacted(self, scope):
        output = self.failing_output(scope)
        self.assertIn(f"FAIL [{scope}] echo [redacted aws-access-key] >/dev/null; ", output)
        self.assertIn("; exit 3 (exit 3)\n    token: [redacted slack-token]\n", output)

    def test_a_failing_setup_commands_printed_tail_is_redacted(self):
        self.assert_redacted("setup")

    def test_a_failing_check_commands_printed_tail_is_redacted(self):
        self.assert_redacted("phase")

    def test_a_failing_proof_commands_printed_tail_is_redacted(self):
        self.assert_redacted("proof")

    def test_the_diff_section_lists_added_lines_by_file_and_line(self):
        self.plan(["echo proof ran"], checks=["test -f new.txt"])
        worktree = self.start("p")["worktree"]
        lines = [f"line {n}\n" for n in range(1, 11)]
        lines[6] = f"token = {github()}\n"
        Path(worktree, "data.txt").write_text("".join(lines))
        self.commit_in(worktree, "new.txt", f"first\n{private_key()}\n{slack()} {aws()}\n")
        with mock.patch.object(proof_runs, "checks_at_start", wraps=proof_runs.checks_at_start) as at_start:
            code, output = self.check()
        self.assertEqual(code, 0, output)
        at_start.assert_called_once()
        proof = self.proof()
        self.assertEqual(section(proof, DIFF_HEADING), [
            "- `data.txt:7` github-token", "- `new.txt:2` private-key",
            "- `new.txt:3` aws-access-key, slack-token"])
        for value in (github(), private_key(), slack(), aws()):
            self.assertNotIn(value, proof)
        # After the last command section, before the start-commit section, which still ends the proof.
        last_command = proof.index("## `echo proof ran`")
        self.assertLess(last_command, proof.index(DIFF_HEADING))
        self.assertLess(proof.index("\n````\n", last_command), proof.index(DIFF_HEADING))
        self.assertLess(proof.index(DIFF_HEADING), proof.index(START_HEADING))
        self.assertTrue(proof.endswith("Every phase check failed there, so each one tests this "
                                       "phase's change.\n"), proof)

    def test_a_clean_diff_gives_none(self):
        self.plan(["echo proof ran"])
        self.commit_in(self.start("p")["worktree"], "new.txt")
        code, output = self.check()
        self.assertEqual(code, 0, output)
        proof = self.proof()
        self.assertTrue(proof.endswith(f"````\n\n{DIFF_HEADING}\n\nnone\n"), proof)
        self.assertNotIn(START_HEADING, proof)

    def test_the_pull_request_proof_demotes_every_section_heading_but_not_output(self):
        self.plan(["echo '## `x`'"], checks=["test -f new.txt"])
        worktree = self.start("p")["worktree"]
        sha = self.commit_in(worktree, "new.txt")
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "p", sha, "pass")[0], 0)
        self.assertEqual(self.run_cli("land", "demo", "p", sha)[0], 0)
        body = proof_runs.proof_for_pr(nebula_store.Nebula("demo"), "p", self.phase_state(self.directory, "p"))
        lines = body.splitlines()
        self.assertEqual([line for line in lines if line.startswith("#")], [
            "#### `echo '## `x`'`", "## `x`", "#### Likely secrets in the diff",
            "#### Phase checks at the start commit"])
        self.assertEqual(lines[lines.index("## `x`") - 1], "````text")
        self.assertEqual(lines[lines.index("#### Likely secrets in the diff") + 2], "none")
        self.assertIn(f"Start commit: `{self.start_sha}`", lines)


class Sandbox(test_sbx.IsolatedFixture):
    """The sandbox runtime, with guests that really run git (test_sbx.ExecutingTransport)."""

    def setUp(self):
        super().setUp()
        self.root = self.local_git_guest()
        commit_on_main(self.repo, {"data.txt": "one\n"})
        (self.directory / "nebula.md").write_text("---\ntitle: test\n---\n## Goal\nRun in the guest.\n")

    def plan(self, label):
        (self.directory / "phases" / f"01-{test_sbx.PHASE}.md").write_text(
            phase_file(test_sbx.PHASE, ["true"], [f"echo {label} pass"], labels=[label]))
        self.start(test_sbx.PHASE)
        work = self.root / self.neb.load_state()["phases"][test_sbx.PHASE]["sbx_guest"]["name"] / "work"
        (work / "data.txt").write_text(f"one\n{aws()}\n")
        return self.submit()

    def test_a_label_that_looks_like_a_secret_is_refused(self):
        label = "sk" + "-" + "a" * 20
        self.plan(label)
        code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertIn("FAIL [proof] proof 2 printed a likely secret (openai-key)", output)
        self.assertNotIn(label, output)
        self.assertFalse((self.directory / "proofs" / f"{test_sbx.PHASE}.md").exists())
        events = [json.loads(line) for line in (self.directory / "ledger.jsonl").read_text().splitlines()]
        self.assertEqual(events[-1]["failed"], [{"scope": "proof", "command": "proof 2"}])

    def test_a_saved_proof_lists_the_diffs_secrets(self):
        self.plan("fixture-scenario")
        code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, 0, output)
        proof = (self.directory / "proofs" / f"{test_sbx.PHASE}.md").read_text()
        self.assertTrue(proof.endswith(f"````\n\n{DIFF_HEADING}\n\n- `data.txt:2` aws-access-key\n"), proof)

    def test_the_frozen_path_fails_on_a_match_without_printing_the_proof(self):
        sha = self.plan("fixture-scenario")
        self.review(sha)
        self.assertEqual(self.cli("land", test_sbx.PHASE, sha)[0], 0)
        self.assertEqual(self.cli("review", "-", sha, "pass")[0], 0)
        real_verify = sbx_pilot.verify
        leaked = slack_tail()

        def verify(*args, **kwargs):
            proof, failed, evidence = real_verify(*args, **kwargs)
            return proof.replace("fixture-scenario pass", f"{leaked} pass"), failed, evidence

        with mock.patch.object(sbx_pilot, "verify", side_effect=verify):
            code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, core.EXIT_FAIL, output)
        lines = output.splitlines()
        self.assertEqual(lines[-2:], [
            "FAIL [proof] proof 2 printed a likely secret (slack-token); proof output goes into the "
            "pull request, so change the command not to print it",
            "fail [proof] proof 2"])
        self.assertNotIn("# Proof", output)
        self.assertNotIn(leaked, output)
        code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, 0, output)
        self.assertIn("# Proof", output)
        self.assertNotIn(DIFF_HEADING, output)


def demo():
    """Run the real `quasar.py check` in a temporary repository: once with a proof command
    that prints a secret, once with a clean proof over a diff that adds one."""
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        repo = base / "repo"
        repo.mkdir()
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("QUASAR_") and k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
        env["QUASAR_HOME"] = str(base / "home")

        def run(*argv, cwd=repo):
            return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL)

        def quasar_cli(*argv):
            proc = run(sys.executable, str(QUASAR), *argv)
            return proc.returncode, proc.stdout + proc.stderr

        for argv in (["init", "-q", "-b", "main"], ["config", "user.email", "demo@example.com"],
                     ["config", "user.name", "Demo"], ["commit", "-q", "--allow-empty", "-m", "init"]):
            assert run("git", *argv).returncode == 0
        directory = Path(quasar_cli("dir", "demo")[1].strip())
        (directory / "nebula.md").write_text("---\ntitle: Demo nebula\n---\n## Goal\nDemonstrate.\n")
        (directory / "phases" / "01-leak.md").write_text(phase_file("leak", [], [PRINT_AWS]))
        (directory / "phases" / "02-clean.md").write_text(phase_file("clean", [], ["echo proof ran"]))
        secret = aws()
        for pid, content in (("leak", "notes\n"), ("clean", f"region = eu-west-1\nkey = {secret}\n")):
            code, out = quasar_cli("start", "demo", pid)
            assert code == 0, out
            worktree = json.loads(out)["worktree"]
            Path(worktree, "config.txt").write_text(content)
            assert run("git", "add", ".", cwd=worktree).returncode == 0
            assert run("git", "commit", "-qm", "add config.txt", cwd=worktree).returncode == 0
            code, out = quasar_cli("check", "demo", pid)
            shown = out.replace(str(base.resolve()), "<tmp>").replace(str(base), "<tmp>")
            print(f"$ quasar.py check demo {pid}   (exit {code})")
            print(shown.rstrip())
            print()
            assert secret not in out
            assert code == (core.EXIT_FAIL if pid == "leak" else 0), out
        proof = (directory / "proofs" / "clean.md").read_text()
        assert secret not in proof
        print("Saved proof of phase clean, its section:")
        print(DIFF_HEADING)
        print()
        print("\n".join(section(proof, DIFF_HEADING)))
        assert not (directory / "proofs" / "leak.md").exists()


if __name__ == "__main__":
    unittest.main()
