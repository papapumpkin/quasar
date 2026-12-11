"""Checks and proof see the commit a phase started from, as $QUASAR_PHASE_START, in both runtimes.

Run: python3 -m unittest -v tests/test_phase_start.py
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_quasar import Fixture, sh  # noqa: E402

from quasar_core import core  # noqa: E402  (test_quasar puts scripts/ on sys.path)
from quasar_core import proof_runs  # noqa: E402  (test_quasar puts scripts/ on sys.path)
from quasar_core import sbx_git  # noqa: E402
from quasar_core import sbx_pilot  # noqa: E402
import test_sbx  # noqa: E402
from quasar_core.sbx_git import Git  # noqa: E402

FROZEN = 'git diff --quiet "$QUASAR_PHASE_START" HEAD -- frozen.txt'
# Counts data.txt's lines in a temporary worktree of the start and on HEAD; passes if HEAD has more.
COMPARE = ('d=$(mktemp -d) && git worktree add -q --detach "$d/start" "$QUASAR_PHASE_START" '
           '&& before=$(grep -c "" "$d/start/data.txt") && after=$(grep -c "" data.txt) '
           '&& git worktree remove --force "$d/start" && rmdir "$d" '
           '&& echo "data.txt lines: $before at start, $after now" && test "$after" -gt "$before"')
FOREIGN = "f" * 40
SECTION = "## Phase checks at the start commit"


def item(command):
    return "  - '" + command.replace("'", "''") + "'"


def phase_file(pid, checks, proof, labels=False):
    lines = ["---", f"id: {pid}", f"title: Phase {pid}", "depends_on: []", "checks:",
             *map(item, checks), *(["proof_labels: [fixture-scenario]"] if labels else []),
             "proof:", *map(item, proof), "---",
             "## Goal", f"Do {pid}.", "", "## Done when", "- it works", ""]
    return "\n".join(lines)


def git_out(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                          stdin=subprocess.DEVNULL).stdout.strip()


def commit_on_main(repo, files):
    for name, content in files.items():
        path = Path(repo, name)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)
    sh("git", "add", ".", cwd=repo)
    sh("git", "commit", "-qm", "before the phase", cwd=repo)
    return git_out("rev-parse", "HEAD", cwd=repo)


class Default(Fixture):
    """The default runtime: commands run in a clean checkout on the host."""

    def setUp(self):
        super().setUp()
        self.start_sha = commit_on_main(self.repo, {"frozen.txt": "frozen\n", "data.txt": "one\n"})

    def plan(self, *checks, pid="p"):
        self.directory = self.write_nebula([phase_file(pid, checks, ["echo proof ran"])])

    def check(self, pid="p"):
        return self.run_cli("check", "demo", pid)

    def test_check_records_the_start_and_status_reports_it(self):
        self.plan(f'test "$QUASAR_PHASE_START" = {self.start_sha}',
                  'test "$QUASAR_PHASE_START" != "$(git rev-parse HEAD)"')
        worktree = self.start("p")["worktree"]
        status = json.loads(self.run_cli("status", "demo", "--json")[1])
        self.assertIn("start_sha", status["phases"]["p"])
        self.assertIsNone(status["phases"]["p"]["start_sha"])
        self.commit_in(worktree, "data.txt", "one\ntwo\n")
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertEqual(self.phase_state(self.directory, "p")["start_sha"], self.start_sha)
        status = json.loads(self.run_cli("status", "demo", "--json")[1])
        self.assertEqual(status["phases"]["p"]["start_sha"], self.start_sha)

    def test_a_value_in_quasars_own_environment_is_replaced(self):
        self.plan(f'test "$QUASAR_PHASE_START" = {self.start_sha}')
        worktree = self.start("p")["worktree"]
        self.commit_in(worktree, "data.txt", "one\ntwo\n")
        with mock.patch.dict(os.environ, {"QUASAR_PHASE_START": FOREIGN}):
            code, output = self.check()
        self.assertEqual(code, 0, output)

    def test_frozen_file_check_fails_only_when_the_phase_changes_the_file(self):
        self.plan(FROZEN)
        worktree = self.start("p")["worktree"]
        self.commit_in(worktree, "data.txt", "one\ntwo\n")
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.commit_in(worktree, "frozen.txt", "thawed\n")
        code, output = self.check()
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertIn(f"FAIL [phase] {FROZEN}", output)

    def test_before_and_after_comparison_leaves_tracked_files_unchanged(self):
        self.plan(COMPARE)
        worktree = self.start("p")["worktree"]
        self.commit_in(worktree, "other.txt")
        code, output = self.check()
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertIn("data.txt lines: 1 at start, 1 now", output)
        self.commit_in(worktree, "data.txt", "one\ntwo\nthree\n")
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertIn("proof captured", output)
        self.assertEqual(len(git_out("worktree", "list", "--porcelain", cwd=self.repo).split("\n\n")), 2)

    def test_start_is_the_tip_the_phase_began_from_after_the_nebula_moves(self):
        self.directory = self.write_nebula([phase_file("a", [FROZEN], ["true"]),
                                            phase_file("b", [], ["true"])])
        worktree = self.start("a")["worktree"]
        self.pass_phase("b", "b.txt")
        tip = git_out("rev-parse", "quasar/demo", cwd=self.repo)
        self.assertNotEqual(tip, self.start_sha)
        self.commit_in(worktree, "a.txt")
        code, output = self.check("a")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.phase_state(self.directory, "a")["start_sha"], self.start_sha)

    # After a passing check, the phase's own checks rerun at the start commit and the proof says which passed.

    def recorded_check(self, pid="p"):
        """Runs `check`; returns its exit code, its output and the commands run in a checkout of each commit."""
        runs = {}
        paths = {}
        real_checkout, real_shell = proof_runs.clean_checkout, proof_runs.run_shell

        @contextlib.contextmanager
        def checkout(neb, phase, sha):
            with real_checkout(neb, phase, sha) as path:
                paths[path] = sha
                runs.setdefault(sha, [])
                yield path

        def shell(command, cwd, timeout, env):
            runs[paths[cwd]].append(command)
            return real_shell(command, cwd, timeout, env)

        with mock.patch.object(proof_runs, "clean_checkout", checkout), \
                mock.patch.object(proof_runs, "run_shell", shell):
            code, output = self.check(pid)
        return code, output, runs

    def proof(self, pid="p"):
        return (self.directory / "proofs" / f"{pid}.md").read_text()

    def check_events(self):
        return [event for event in map(json.loads, (self.directory / "ledger.jsonl").read_text().splitlines())
                if event["event"] == "check"]

    def test_passing_check_is_listed_and_failing_check_is_not(self):
        self.plan("test -f frozen.txt", "test -f new.txt")
        sha = self.commit_in(self.start("p")["worktree"], "new.txt")
        code, output, runs = self.recorded_check()
        self.assertEqual(code, 0, output)
        self.assertEqual(runs[self.start_sha], ["test -f frozen.txt", "test -f new.txt"])
        self.assertTrue(self.proof().endswith(
            f"{SECTION}\n\nStart commit: `{self.start_sha}`\n\n"
            "These phase checks already passed there, so they don't test this phase's change "
            "(they may still be useful guards):\n\n- `test -f frozen.txt`\n"), self.proof())
        lines = output.splitlines()
        note = (f"note: 1 of 2 phase checks already passed at the start commit {self.start_sha[:10]}; "
                "the proof lists them")
        self.assertEqual(lines[lines.index(note) + 1], f"ok: all checks pass and proof captured at {sha[:10]}")
        self.assertEqual(self.phase_state(self.directory, "p")["start_check"],
                         {"sha": self.start_sha, "checks": ["test -f frozen.txt", "test -f new.txt"],
                          "passed": ["test -f frozen.txt"], "error": None})
        self.assertEqual(self.check_events()[-1]["passed_at_start"], ["test -f frozen.txt"])

    def test_a_check_failing_at_the_start_prints_no_failure(self):
        self.plan("test -f new.txt")
        self.commit_in(self.start("p")["worktree"], "new.txt")
        code, output, runs = self.recorded_check()
        self.assertEqual(code, 0, output)
        self.assertEqual(runs[self.start_sha], ["test -f new.txt"])
        self.assertNotIn("FAIL", output)
        self.assertNotIn("note:", output)
        self.assertTrue(self.proof().endswith(
            f"{SECTION}\n\nStart commit: `{self.start_sha}`\n\n"
            "Every phase check failed there, so each one tests this phase's change.\n"), self.proof())
        self.assertEqual(self.check_events()[-1]["passed_at_start"], [])

    def test_nebula_checks_are_never_run_at_the_start(self):
        self.plan("test -f new.txt")
        self.commit_in(self.start("p")["worktree"], "new.txt")
        code, output, runs = self.recorded_check()
        self.assertEqual(code, 0, output)
        self.assertIn("pass [nebula] test -f README.md", output)
        self.assertNotIn("test -f README.md", runs[self.start_sha])

    def test_phase_without_its_own_checks_gets_no_start_run(self):
        self.plan()
        self.commit_in(self.start("p")["worktree"], "new.txt")
        code, output, runs = self.recorded_check()
        self.assertEqual(code, 0, output)
        self.assertNotIn(self.start_sha, runs)
        self.assertNotIn(SECTION, self.proof())
        self.assertNotIn("start_check", self.phase_state(self.directory, "p"))
        self.assertNotIn("passed_at_start", self.check_events()[-1])

    def test_failing_check_or_proof_triggers_no_start_run(self):
        self.directory = self.write_nebula([phase_file("p", ["test -f new.txt"], ["test -f proof.txt"])])
        worktree = self.start("p")["worktree"]
        self.commit_in(worktree, "other.txt")
        code, output, runs = self.recorded_check()
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertNotIn(self.start_sha, runs)
        self.commit_in(worktree, "new.txt")
        code, output, runs = self.recorded_check()
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertIn("FAIL [proof] test -f proof.txt", output)
        self.assertNotIn(self.start_sha, runs)
        self.assertNotIn("start_check", self.phase_state(self.directory, "p"))
        self.assertFalse(any("passed_at_start" in event for event in self.check_events()))

    def test_second_check_with_the_same_start_and_checks_reuses_the_result(self):
        self.plan("test -f frozen.txt", "test -f new.txt")
        worktree = self.start("p")["worktree"]
        self.commit_in(worktree, "new.txt")
        self.assertEqual(self.recorded_check()[0], 0)
        cached = self.phase_state(self.directory, "p")["start_check"]
        sha = self.commit_in(worktree, "more.txt")
        code, output, runs = self.recorded_check()
        self.assertEqual(code, 0, output)
        self.assertEqual(list(runs), [sha])
        self.assertIn("note: 1 of 2 phase checks already passed", output)
        self.assertTrue(self.proof().endswith("- `test -f frozen.txt`\n"), self.proof())
        self.assertEqual(self.phase_state(self.directory, "p")["start_check"], cached)
        self.assertEqual([event["passed_at_start"] for event in self.check_events()],
                         [["test -f frozen.txt"], ["test -f frozen.txt"]])

    def test_setup_failing_at_the_start_is_reported_and_the_check_still_passes(self):
        self.plan("test -f frozen.txt")
        (self.directory / "nebula.md").write_text(
            "---\ntitle: Demo nebula\nsetup:\n  - test -f new.txt\n---\n## Goal\nDemonstrate.\n")
        sha = self.commit_in(self.start("p")["worktree"], "new.txt")
        code, output, runs = self.recorded_check()
        self.assertEqual(code, 0, output)
        self.assertEqual(runs[self.start_sha], ["test -f new.txt"])
        self.assertNotIn("FAIL", output)
        self.assertNotIn("note:", output)
        self.assertEqual(output.splitlines()[-2], f"ok: all checks pass and proof captured at {sha[:10]}")
        error = "setup command `test -f new.txt` failed (exit 1)"
        self.assertTrue(self.proof().endswith(
            f"{SECTION}\n\nStart commit: `{self.start_sha}`\n\n"
            f"Could not run the phase checks there: {error}.\n"), self.proof())
        self.assertEqual(self.phase_state(self.directory, "p")["start_check"],
                         {"sha": self.start_sha, "checks": ["test -f frozen.txt"], "passed": [], "error": error})
        self.assertEqual(self.check_events()[-1]["passed_at_start"], [])


class Sandbox(test_sbx.IsolatedFixture):
    """The sandbox runtime, with guests that really run git (test_sbx.ExecutingTransport)."""

    def setUp(self):
        super().setUp()
        self.root = self.local_git_guest()
        self.start_sha = commit_on_main(self.repo, {"frozen.txt": "frozen\n", "data.txt": "one\n"})
        (self.directory / "nebula.md").write_text("---\ntitle: test\n---\n## Goal\nRun in the guest.\n")
        self.coder_work = None

    def plan(self, *checks):
        (self.directory / "phases" / f"01-{test_sbx.PHASE}.md").write_text(
            phase_file(test_sbx.PHASE, checks, ["echo fixture-scenario pass"], labels=True))
        self.start(test_sbx.PHASE)
        self.coder_work = self.root / self.neb.load_state()["phases"][test_sbx.PHASE]["sbx_guest"]["name"] / "work"

    def edit(self, name, content):
        path = self.coder_work / name
        path.write_bytes(content) if isinstance(content, bytes) else path.write_text(content)
        return self.submit()

    def verifier(self):
        """The guest of the latest verification."""
        return next(name for kind, name, *rest in reversed(self.runtime.history)
                    if kind == "execute" and "git unpack-objects" in rest[0])

    def test_verifier_guest_holds_exactly_the_start_and_later_commits(self):
        self.plan("true")
        sha = self.edit("data.txt", "one\ntwo\n")
        code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, 0, output)
        guest = self.verifier()
        expected = {self.start_sha, *git_out("rev-list", sha, "^" + self.start_sha, cwd=self.repo).split()}
        self.assertEqual(set(self.runtime.guest_git(guest, "rev-list", "--all").split()), expected)
        self.assertEqual(len(expected), 2)
        work = self.root / guest / "work"
        self.assertEqual((work / ".git" / "shallow").read_text().split(), [self.start_sha])
        self.assertEqual(self.runtime.guest_git(guest, "for-each-ref"), "")
        self.assertEqual(self.runtime.guest_git(guest, "rev-parse", "HEAD").strip(), sha)
        self.assertEqual(self.runtime.guest_git(guest, "rev-parse", "--abbrev-ref", "HEAD").strip(), "HEAD")

    def test_coder_guest_seed_is_unchanged(self):
        self.plan("true")
        guest = self.coder_work.parent.name
        self.assertEqual(self.runtime.guest_git(guest, "rev-list", "--all").split(), [self.start_sha])
        self.assertEqual((self.coder_work / ".git" / "shallow").read_text().split(), [self.start_sha])
        self.assertNotEqual(self.runtime.guest_git(guest, "for-each-ref"), "")

    def test_history_seed_holds_every_commit_and_shallow_lists_the_boundary(self):
        self.plan("true")
        sh("git", "checkout", "-qb", "side", cwd=self.repo)
        commits = [commit_on_main(self.repo, {"data.txt": f"{n}\n"}) for n in range(3)]
        guest = self.runtime.create()
        sbx_pilot.seed(self.runtime, guest, Git(self.repo), commits[-1], self.start_sha)
        name = guest["name"]
        self.assertEqual(set(self.runtime.guest_git(name, "rev-list", "--all").split()), {self.start_sha, *commits})
        self.assertEqual((self.root / name / "work" / ".git" / "shallow").read_text().split(), [self.start_sha])
        self.assertEqual(self.runtime.guest_git(name, "for-each-ref"), "")
        self.assertIn("1 file changed", self.runtime.guest_git(name, "diff", "--stat", self.start_sha, "HEAD"))

    def test_frozen_file_check_fails_only_when_the_phase_changes_the_file(self):
        self.plan(FROZEN)
        self.edit("data.txt", "one\ntwo\n")
        code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, 0, output)
        self.edit("frozen.txt", "thawed\n")
        code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.assertIn(f"fail [check] exit 1: {FROZEN}", output)

    def test_before_and_after_comparison_leaves_tracked_files_unchanged(self):
        self.plan(COMPARE)
        self.edit("other.txt", "x\n")
        code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, core.EXIT_FAIL, output)
        self.edit("data.txt", "one\ntwo\nthree\n")
        code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, 0, output)
        guest = self.verifier()
        self.assertEqual(self.runtime.guest_git(guest, "status", "--porcelain"), "")
        self.assertEqual(len(self.runtime.guest_git(guest, "worktree", "list").splitlines()), 1)

    def test_a_value_in_quasars_own_environment_is_replaced(self):
        self.plan(f'test "$QUASAR_PHASE_START" = {self.start_sha}')
        self.edit("data.txt", "one\ntwo\n")
        # The executing fake inherits this process's environment, unlike a real guest.
        with mock.patch.dict(os.environ, {"QUASAR_PHASE_START": FOREIGN}):
            code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, 0, output)

    def passed(self):
        sha = self.edit("data.txt", "one\ntwo\n")
        self.review(sha)
        self.assertEqual(self.cli("land", test_sbx.PHASE, sha)[0], 0)
        self.assertEqual(self.cli("review", "-", sha, "pass")[0], 0)
        return sha

    def recheck(self):
        with mock.patch.object(self.runtime, "execute", wraps=self.runtime.execute) as execute:
            code, output = self.cli("check", test_sbx.PHASE)
        return code, output, [call.args[1] for call in execute.call_args_list]

    def test_recheck_of_a_passed_phase_uses_the_stored_start(self):
        self.plan(f'test "$QUASAR_PHASE_START" = {self.start_sha}')
        sha = self.passed()
        self.assertEqual(self.neb.load_state()["phases"][test_sbx.PHASE]["start_sha"], self.start_sha)
        code, output, argvs = self.recheck()
        self.assertEqual(code, 0, output)
        self.assertNotEqual(self.start_sha, sha)
        steps = [argv for argv in argvs if argv[-1] in ("true", "echo fixture-scenario pass")
                 or argv[-1].startswith("test ")]
        self.assertEqual(len(steps), 2)
        for argv in steps:
            self.assertEqual(argv[:2], ["env", f"QUASAR_PHASE_START={self.start_sha}"])
        self.assertEqual(len(self.runtime.guest_git(self.verifier(), "rev-list", "--all").split()), 2)

    def test_passed_phase_without_a_start_runs_unset_with_one_notice_and_a_single_commit(self):
        self.plan("true")
        sha = self.passed()
        path = self.neb.state_path
        state = json.loads(path.read_text())
        del state["phases"][test_sbx.PHASE]["start_sha"]
        path.write_text(json.dumps(state))
        code, output, argvs = self.recheck()
        self.assertEqual(code, 0, output)
        notices = [line for line in output.splitlines() if "QUASAR_PHASE_START" in line]
        self.assertEqual(notices, [f"note: phase {test_sbx.PHASE} passed before quasar recorded where it "
                                   "started; QUASAR_PHASE_START is unset"])
        self.assertFalse(any(argv[0] == "env" for argv in argvs))
        guest = self.verifier()
        self.assertEqual(self.runtime.guest_git(guest, "rev-list", "--all").split(), [sha])
        self.assertEqual((self.root / guest / "work" / ".git" / "shallow").read_text().split(), [sha])
        self.assertNotEqual(self.runtime.guest_git(guest, "for-each-ref"), "")

    SKIPPED = ("note: phase checks were not run at the start commit: "
               "the sbx runtime returns only exit statuses")

    def test_passing_check_says_the_start_run_was_skipped_and_runs_nothing_there(self):
        self.plan("true")
        self.edit("data.txt", "one\ntwo\n")
        with mock.patch.object(proof_runs, "clean_checkout") as checkout:
            code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, 0, output)
        checkout.assert_not_called()
        self.assertEqual([line for line in output.splitlines() if line.startswith("note:")], [self.SKIPPED])
        self.assertNotIn(SECTION, (self.neb.proofs_dir / f"{test_sbx.PHASE}.md").read_text())
        self.assertNotIn("start_check", self.neb.load_state()["phases"][test_sbx.PHASE])

    def test_recheck_of_a_passed_phase_prints_no_skipped_start_run_note(self):
        self.plan("true")
        self.passed()
        code, output, _ = self.recheck()
        self.assertEqual(code, 0, output)
        self.assertNotIn(self.SKIPPED, output)

    def test_history_pack_over_the_limit_fails_at_the_isolation_boundary(self):
        limit = 64 * 1024
        self.start_sha = commit_on_main(self.repo, {"data.bin": os.urandom(40 * 1024)})
        self.plan("true")
        self.edit("data.bin", os.urandom(40 * 1024))
        with mock.patch.object(sbx_git, "TREE_LIMIT", limit):
            code, output = self.cli("check", test_sbx.PHASE)
        self.assertEqual(code, core.EXIT_FAIL, output)
        line = next(line for line in output.splitlines() if line.startswith("fail: isolated verification"))
        self.assertRegex(line, rf"^fail: isolated verification boundary: phase history pack is \d+ bytes, "
                               rf"over the {limit}-byte limit$")
        self.assertGreater(int(line.split(" is ")[1].split()[0]), limit)
