"""Tests for scripts/quasar.py and scripts/guard.py. Run: python3 -m unittest discover tests"""

import atexit
import contextlib
import hashlib
import html
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import threading
import unittest.mock
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

from browser import CHROME, Chrome, SharedChrome  # noqa: E402
import fake_judge_server  # noqa: E402
import guard  # noqa: E402
import judge  # noqa: E402
import quasar  # noqa: E402
import view  # noqa: E402


def sh(*args, cwd, env=None) -> str:
    """Run a command in cwd, git through quasar.run_git; raise CalledProcessError
    if it fails, else return its stripped stdout."""
    if args[0] == "git":
        proc = quasar.run_git(*args[1:], cwd=cwd, env=env, capture_output=True, text=True)
        proc.check_returncode()
    else:
        proc = subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, text=True)
    return proc.stdout.strip()


NEBULA_MD = """\
---
title: Demo nebula
checks:
  - test -f README.md
---
## Goal
Demonstrate the scheduler.

## Decisions
- Start small.
"""


def phase(pid, deps=(), checks=(), done="- it works", proof=("ls",), lands=None):
    lines = ["---", f"id: {pid}", f"title: Phase {pid}", "depends_on: [" + ", ".join(deps) + "]"] + \
            ([] if lands is None else [f"lands: {lands}"]) + ["checks:"] + [f'  - "{c}"' for c in checks] + \
            ["proof:"] + [f'  - "{c}"' for c in proof] + ["---"]
    body = f"""
## Goal
Do {pid}.

## Context
None.

## Contracts
None.

## Deliverables
- New: {pid} works

## Done when
{done}

## Out of scope
Everything else.
"""
    return "\n".join(lines) + body


_template: Path | None = None


def template_repo() -> Path:
    """The repository every Fixture starts from, made once per process and removed
    when it exits: on main, one commit `init` of README.md, the test identity, and
    no automatic maintenance (after a commit git would otherwise start a detached
    `git maintenance run --auto` that nothing waits for). Copying it is far
    cheaper than the five git commands that make it."""
    global _template
    if _template is None:
        folder = Path(tempfile.mkdtemp(prefix="fixture-template-"))
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        repo = folder / "repo"
        repo.mkdir()
        sh("git", "init", "-q", "-b", "main", cwd=repo)
        sh("git", "config", "user.email", "t@example.com", cwd=repo)
        sh("git", "config", "user.name", "Test", cwd=repo)
        sh("git", "config", "maintenance.auto", "false", cwd=repo)
        (repo / "README.md").write_text("hello\n")
        sh("git", "add", ".", cwd=repo)
        sh("git", "commit", "-qm", "init", cwd=repo)
        _template = repo
    return _template


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        shutil.copytree(template_repo(), self.repo, symlinks=True)
        self.home = base / "home"
        self._env = os.environ.get("QUASAR_HOME")
        os.environ["QUASAR_HOME"] = str(self.home)
        self._cwd = os.getcwd()
        os.chdir(self.repo)
        # A cleanup, not tearDown: cleanups run after tearDown, last first, so the
        # ones a test adds (stopping a viewer it started) still find the repo and
        # QUASAR_HOME they need.
        self.addCleanup(self._restore)

    def _restore(self):
        os.chdir(self._cwd)
        if self._env is None:
            os.environ.pop("QUASAR_HOME", None)
        else:
            os.environ["QUASAR_HOME"] = self._env
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = quasar.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def write_nebula(self, phases, name="demo"):
        code, out = self.run_cli("dir", name)
        self.assertEqual(code, 0, out)
        d = Path(out.strip())
        (d / "nebula.md").write_text(NEBULA_MD)
        for i, text in enumerate(phases, 1):
            pid = text.split("id: ", 1)[1].split("\n", 1)[0]
            (d / "phases" / f"{i:02d}-{pid}.md").write_text(text)
        return d

    def start(self, pid, name="demo"):
        code, out = self.run_cli("start", name, pid)
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def pass_phase(self, pid, filename, note=None, name="demo"):
        info = self.start(pid, name)
        sha = self.commit_in(info["worktree"], filename)
        self.assertEqual(self.run_cli("check", name, pid)[0], 0)
        self.assertEqual(self.run_cli("review", name, pid, sha, "pass")[0], 0)
        argv = ["land", name, pid, sha] + (["--note", note] if note else [])
        code, out = self.run_cli(*argv)
        self.assertEqual(code, 0, out)
        return sha

    def phase_state(self, d, pid):
        return json.loads((d / "state.json").read_text())["phases"][pid]

    def commit_in(self, worktree, filename, content="x\n"):
        Path(worktree, filename).write_text(content)
        sh("git", "add", ".", cwd=worktree)
        sh("git", "commit", "-qm", f"add {filename}", cwd=worktree)
        return sh("git", "rev-parse", "HEAD", cwd=worktree)


LOADERS_SCRIPT = r"""
import argparse, contextlib, io, json, runpy, sys
path = sys.argv[1]
sys.argv = [path, "--help"]
try:
    with contextlib.redirect_stdout(io.StringIO()):
        runpy.run_path(path, run_name="__main__")
except SystemExit:
    tb = sys.exc_info()[2]
    while tb.tb_frame.f_code.co_filename != path or tb.tb_frame.f_code.co_name != "<module>":
        tb = tb.tb_next
    g = tb.tb_frame.f_globals
neb = g["Nebula"]("demo")
neb.dir.mkdir(parents=True)
(neb.dir / "nebula.md").write_text("---\ntitle: x\n---\n")
loaded = {}
for _ in range(2):
    loaded["lessons"] = g["_lessons"]()
    loaded["ledger"] = g["_ledger"]()
    loaded["view"] = g["_viewer"](neb)
    loaded["judge"] = g["_judge"]()
    loaded["judge_setup"] = g["_judge_setup"]()
    loaded["audit"] = g["_audit"]()
    loaded["experiment"] = g["_experiment"]()
    loaded["scheduler"] = g["_sibling"]("scheduler")
    loaded["codex_agents"] = g["_sibling"]("codex_agents")
    loaded["sbx_pilot"] = g["_sbx"]()
    with contextlib.redirect_stdout(io.StringIO()):
        g["cmd_signals"](argparse.Namespace(nebulas=[], json=True))
import audit, codex_agents, dream_signals, experiment, judge, lessons, scheduler, sbx_pilot, sbx_runtime
running = sys.modules["quasar"]
print(json.dumps({
    "registered": running.__dict__ is g,
    "lessons": lessons.quasar is running,
    "dream_signals": dream_signals.quasar is running,
    "audit": audit.quasar is running,
    "experiment": experiment.quasar is running and experiment.audit is audit,
    "scheduler": scheduler.quasar is running,
    "codex_agents": codex_agents.quasar is running,
    "sbx_pilot": sbx_pilot.quasar is running,
    "one_error": (lessons.quasar.QuasarError is dream_signals.QuasarError
                  is sbx_runtime.QuasarError is g["QuasarError"]),
    "judge_sections": judge.phase_done_when({"body": "## Done when\n- it works\n"}) == ["it works"]
                      and running.sections is g["sections"],
    "copies": sorted(n for n, m in sys.modules.items()
                     if getattr(m, "__file__", None) == path and n != "__main__"),
    "same_modules": all(loaded[n] is sys.modules[n] for n in loaded),
    "path_entries": sys.path.count(str(__import__("pathlib").Path(path).parent)),
}))
"""


class RunGitTests(Fixture):
    """quasar.run_git behaves as subprocess.run(["git", ...], cwd=...), started
    by absolute path with -C so Python can use posix_spawn."""

    def both(self, *args, **kwargs):
        return (quasar.run_git(*args, cwd=self.repo, capture_output=True, **kwargs),
                subprocess.run(["git", *args], cwd=self.repo, capture_output=True, **kwargs))

    def assertSameResult(self, *args, **kwargs):
        fast, plain = self.both(*args, **kwargs)
        self.assertEqual((fast.returncode, fast.stdout, fast.stderr),
                         (plain.returncode, plain.stdout, plain.stderr))
        return fast

    def test_output_matches_subprocess_run(self):
        sha = self.assertSameResult("rev-parse", "HEAD", text=True).stdout.strip()
        self.assertRegex(sha, r"^[0-9a-f]{40}$")
        self.assertSameResult("log", "--format=%s %ae")
        self.assertSameResult("show", "HEAD:README.md", text=True)
        self.assertSameResult("show-ref", "--verify", "--quiet", "refs/heads/missing")
        self.assertSameResult("rev-parse", "--verify", "no-such-ref", text=True)

    def test_relative_paths_resolve_from_the_folder(self):
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "f.txt").write_text("f\n")
        os.chdir(Path(self.tmp.name))
        fast = quasar.run_git("add", "sub/f.txt", cwd=self.repo)
        self.assertEqual(fast.returncode, 0)
        self.assertSameResult("ls-files", "--", "sub", text=True)
        self.assertSameResult("rev-parse", "--show-prefix", text=True)
        self.assertEqual(quasar.run_git("rev-parse", "--show-prefix", cwd=self.repo / "sub",
                                        capture_output=True, text=True).stdout, "sub/\n")

    def test_input_env_and_check_pass_through(self):
        env = {**os.environ, "GIT_AUTHOR_NAME": "Someone Else"}
        fast, plain = self.both("hash-object", "--stdin", input=b"blob\n")
        self.assertEqual(fast.stdout, plain.stdout)
        fast, plain = self.both("var", "GIT_AUTHOR_IDENT", env=env, text=True)
        self.assertTrue(fast.stdout.startswith("Someone Else <"), fast.stdout)
        self.assertEqual(fast.stdout.split(">")[0], plain.stdout.split(">")[0])
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            quasar.run_git("rev-parse", "--verify", "no-such-ref", cwd=self.repo,
                           capture_output=True, check=True)
        self.assertEqual(raised.exception.returncode, 128)

    def test_runs_git_by_absolute_path_with_the_folder(self):
        proc = quasar.run_git("rev-parse", "HEAD", cwd=self.repo, capture_output=True)
        self.assertEqual(proc.args[0], shutil.which("git"))
        self.assertEqual(proc.args[1:], ["-C", str(self.repo), "rev-parse", "HEAD"])
        with unittest.mock.patch.object(os, "posix_spawn", wraps=os.posix_spawn) as spawn:
            quasar.run_git("rev-parse", "HEAD", cwd=self.repo, capture_output=True)
        self.assertEqual(spawn.called, subprocess._USE_POSIX_SPAWN)

    def test_missing_folder_raises_as_subprocess_run(self):
        missing = Path(self.tmp.name) / "missing"
        with self.assertRaises(FileNotFoundError) as plain:
            subprocess.run(["git", "status"], cwd=missing, capture_output=True)
        with self.assertRaises(FileNotFoundError) as fast:
            quasar.run_git("status", cwd=missing, capture_output=True)
        self.assertEqual((fast.exception.errno, fast.exception.filename),
                         (plain.exception.errno, plain.exception.filename))

    def test_git_missing_from_path_raises_as_subprocess_run(self):
        env = {**os.environ, "PATH": str(Path(self.tmp.name) / "empty")}
        with self.assertRaises(FileNotFoundError) as plain:
            subprocess.run(["git", "status"], cwd=self.repo, env=env, capture_output=True)
        with self.assertRaises(FileNotFoundError) as fast:
            quasar.run_git("status", cwd=self.repo, env=env, capture_output=True)
        self.assertEqual(fast.exception.filename, plain.exception.filename)


class AuditLearningLoaderTests(Fixture):
    def test_audit_learning_loaders_share_the_running_module(self):
        script = Path(self.tmp.name) / "loaders.py"
        script.write_text(LOADERS_SCRIPT)
        path = str(ROOT / "scripts" / "quasar.py")
        proc = subprocess.run([sys.executable, str(script), path], cwd=self.repo, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {
            "registered": True, "lessons": True, "dream_signals": True, "audit": True,
            "experiment": True, "scheduler": True, "codex_agents": True, "sbx_pilot": True, "one_error": True,
            "judge_sections": True, "copies": ["quasar"], "same_modules": True, "path_entries": 1})
        source = (ROOT / "scripts" / "quasar.py").read_text()
        self.assertEqual(source.count("sys.path.insert("), 1)
        self.assertEqual(len(re.findall(r'_sibling\("', source)), 12)


class FrontmatterTests(unittest.TestCase):
    def test_scalars_lists_and_quotes(self):
        meta, body = quasar.parse_frontmatter(textwrap.dedent("""\
            ---
            id: a  # comment
            depends_on: [b, "c"]
            checks:
              - "go test ./..."
              - grep -q 'x: y' file
            empty: []
            ---
            ## Goal
            text
            """))
        self.assertEqual(meta["id"], "a")
        self.assertEqual(meta["depends_on"], ["b", "c"])
        self.assertEqual(meta["checks"], ["go test ./...", "grep -q 'x: y' file"])
        self.assertEqual(meta["empty"], [])
        self.assertEqual(quasar.sections(body)["goal"], "text")

    def test_unclosed_frontmatter(self):
        with self.assertRaises(quasar.QuasarError):
            quasar.parse_frontmatter("---\nid: a\n")


class ValidateTests(Fixture):
    def test_valid_nebula(self):
        self.write_nebula([phase("a"), phase("b", ["a"])])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("2 phases", out)

    def test_unknown_dependency_and_cycle(self):
        self.write_nebula([phase("a", ["c"]), phase("b", ["c"]), phase("c", ["b"])])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"dependency cycle: (b -> c -> b|c -> b -> c)")

    def test_missing_dependency(self):
        self.write_nebula([phase("a", ["ghost"])])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1)
        self.assertIn("unknown phase 'ghost'", out)

    def test_missing_done_when(self):
        self.write_nebula([phase("a").replace("## Done when", "## Something")])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1)
        self.assertIn("## Done when", out)

    def test_duplicate_ids(self):
        d = self.write_nebula([phase("a")])
        (d / "phases" / "02-dup.md").write_text(phase("a"))
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1)
        self.assertIn("duplicate id", out)

    def test_nebula_lives_outside_repo(self):
        d = self.write_nebula([phase("a")])
        self.assertTrue(str(d).startswith(str(self.home.resolve())))
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=self.repo,
                                        capture_output=True, text=True).stdout, "")


class DeliverablesTests(Fixture):
    BODY = """\
## Goal
Do it.

## Deliverables
- New: a page you can open

- Changed: the `validate` command
- Moved: the docs, to docs/
- Removed: the old flag
- You'll notice: old nebulas warn once
- You\u2019ll notice: a curly apostrophe works too

## Done when
- it works
"""

    def with_deliverables(self, items):
        return phase("a").replace("## Deliverables\n- New: a works\n", "## Deliverables\n" + items)

    def test_parses_every_kind_in_order_and_skips_blank_lines(self):
        self.assertEqual(quasar.deliverables(self.BODY), [
            ("New", "a page you can open"), ("Changed", "the `validate` command"),
            ("Moved", "the docs, to docs/"), ("Removed", "the old flag"),
            ("You'll notice", "old nebulas warn once"), ("You'll notice", "a curly apostrophe works too")])

    def test_no_section_is_an_empty_list(self):
        self.assertEqual(quasar.deliverables("## Goal\nDo it.\n\n## Done when\n- it works\n"), [])

    def test_prose_nested_and_bad_items_are_left_out(self):
        body = ("## Deliverables\nWhat you get:\n- New: one\n  - New: nested\n- new: lower case\n"
                "- Added: two\n- Changed:\n- Removed: three\n")
        self.assertEqual(quasar.deliverables(body), [("New", "one"), ("Removed", "three")])

    def test_validate_accepts_a_good_list(self):
        self.write_nebula([self.with_deliverables("- New: a page\n- You'll notice: a mark once\n")])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Deliverables", out)

    def test_validate_errors_on_an_unknown_kind_naming_file_and_item(self):
        self.write_nebula([self.with_deliverables("- New: a page\n- Added: a button\n")])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1, out)
        self.assertIn("01-a.md: '## Deliverables' item '- Added: a button' needs a kind, one of "
                      "New, Changed, Moved, Removed, You'll notice", out)

    def test_validate_errors_on_a_lower_case_kind(self):
        self.write_nebula([self.with_deliverables("- new: a page\n")])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1, out)
        self.assertIn("'- new: a page' needs a kind", out)

    def test_validate_errors_on_an_empty_item(self):
        self.write_nebula([self.with_deliverables("- Changed:\n")])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1, out)
        self.assertIn("01-a.md: '## Deliverables' item '- Changed:' has no text after the colon", out)

    def test_validate_warns_on_prose_and_nested_bullets(self):
        self.write_nebula([self.with_deliverables("You get:\n- New: a page\n  - New: nested\n")])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("01-a.md: '## Deliverables' line 'You get:' is not a '- Kind: text' item", out)
        self.assertIn("line '- New: nested' is not a '- Kind: text' item", out)

    def test_validate_warns_when_a_phase_has_none(self):
        self.write_nebula([phase("a").replace("## Deliverables\n- New: a works\n", "")])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("01-a.md: no '## Deliverables' section", out)


class FlowTests(Fixture):
    def test_ready_order_follows_dependencies(self):
        self.write_nebula([phase("a"), phase("b"), phase("c", ["a", "b"])])
        code, out = self.run_cli("ready", "demo")
        self.assertEqual(out.split(), ["a", "b"])

    def test_start_lists_the_branches_once(self):
        self.write_nebula([phase("a")])
        for attempt in ("first", "again"):
            with self.subTest(attempt), \
                    unittest.mock.patch.object(quasar, "run_git", wraps=quasar.run_git) as run_git:
                self.start("a")
            asked = [call.args for call in run_git.call_args_list
                     if {"for-each-ref", "show-ref"} & set(call.args)]
            self.assertEqual(asked, [("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads/")])

    def test_full_phase_lifecycle(self):
        self.write_nebula([phase("a", checks=["test -f a.txt"]), phase("b", ["a"])])
        info = self.start("a")
        self.assertTrue(Path(info["worktree"]).is_dir())
        # cannot start b before a passes
        code, out = self.run_cli("start", "demo", "b")
        self.assertEqual(code, 1)
        # checks fail before the work exists
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1)
        self.assertIn("FAIL [phase] test -f a.txt", out)
        sha = self.commit_in(info["worktree"], "a.txt")
        # landing and approval both need passing checks
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 1)
        self.assertIn("checks and proof have not passed", out)
        code, out = self.run_cli("review", "demo", "a", sha, "pass")
        self.assertEqual(code, 1)
        self.assertIn("checks and proof have not passed", out)
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        code, out = self.run_cli("land", "demo", "a", sha, "--note", "added a.txt")
        self.assertEqual(code, 0, out)
        self.assertTrue(Path(info["worktree"]).is_dir())
        self.assertIn(f"worktree retained at {info['worktree']}", out)
        nebula_head = subprocess.run(["git", "rev-parse", "quasar/demo"], cwd=self.repo,
                                     capture_output=True, text=True).stdout.strip()
        self.assertEqual(nebula_head, sha)
        code, out = self.run_cli("ready", "demo")
        self.assertEqual(out.split(), ["b"])
        code, out = self.run_cli("summary", "demo")
        self.assertIn("- [x] **Phase a** (`a`): added a.txt", out)

    def test_land_refuses_when_nebula_branch_checked_out(self):
        self.write_nebula([phase("a")])
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        sh("git", "checkout", "-q", "quasar/demo", cwd=self.repo)
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 1)
        self.assertIn("checked out", out)
        sh("git", "checkout", "-q", "main", cwd=self.repo)
        self.assertEqual(self.run_cli("land", "demo", "a", sha)[0], 0)

    def test_audit_safe_landing(self):
        sh("git", "config", "core.trustctime", "false", cwd=self.repo)
        self.commit_in(self.repo, ".gitignore", "ignored.txt\n")
        (self.repo / "omitted").mkdir()
        self.commit_in(self.repo, "omitted/file.txt")
        modes = ("integrate", "throwaway")
        review_histories = ("same-sha", "rejected-rebase", "revoked-source", "unrelated-older",
                            "legacy-source")
        spec = [phase(mode, lands=str(mode == "integrate").lower()) for mode in modes]
        spec += [phase(f"{mode}-{suffix}", lands=str(mode == "integrate").lower())
                 for mode in modes for suffix in ("concurrent", "sparse")]
        spec += [phase(history, lands="false") for history in review_histories]
        spec += [phase(f"advance-{history}") for history in ("rejected-rebase", "revoked-source", "legacy-source")]
        d = self.write_nebula(spec)

        def checked_review(pid, sha, verdict="pass"):
            if verdict == "pass":
                code, out = self.run_cli("check", "demo", pid)
                self.assertEqual(code, 0, out)
            code, out = self.run_cli("review", "demo", pid, sha, verdict)
            self.assertEqual(code, 0, out)

        def prepare(pid):
            info = self.start(pid)
            wt = Path(info["worktree"])
            sha = self.commit_in(wt, f"{pid}.txt")
            checked_review(pid, sha)
            return info, wt, sha

        def refs(info):
            return self.branch_head(info["nebula_branch"]), self.branch_head(info["branch"])

        evidence = []

        def land_retained(pid, info, wt, sha):
            integration_before = refs(info)[0]
            code, out = self.run_cli("land", "demo", pid, sha)
            self.assertEqual(code, 0, out)
            retained = f"worktree retained at {wt}"
            self.assertIn(retained, out.splitlines())
            self.assertTrue(wt.is_dir())
            self.assertEqual(self.phase_state(d, pid)["status"], "passed")
            self.assertEqual(refs(info), (sha if info["lands"] else integration_before, sha))
            event = json.loads((d / "ledger.jsonl").read_text().splitlines()[-1])
            self.assertEqual((event["event"], event["phase"], event["outcome"]),
                             ("land", pid, "landed" if info["lands"] else "passed-no-land"))
            evidence.append(f"{pid}: land={code}, passed, " +
                            retained.replace(str(wt), "<phase-worktree>"))

        def edit_preserving_stat(wt, path, flag):
            # Put the cached mtime well before the index write so racy-index
            # checks cannot accidentally expose the edit.
            os.utime(path, (1_700_000_000, 1_700_000_000))
            sh("git", "update-index", "--refresh", cwd=wt)
            sh("git", "update-index", flag, path.name, cwd=wt)
            old_stat = path.stat()
            content = b"y\n"
            self.assertEqual(len(content), old_stat.st_size)
            path.write_bytes(content)
            os.utime(path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
            self.assertEqual(path.stat().st_mtime_ns, old_stat.st_mtime_ns)
            return content

        for mode in modes:
            info, wt, sha = prepare(mode)
            edited = wt / f"{mode}.txt"
            index = Path(self.out("git", "rev-parse", "--path-format=absolute", "--git-path",
                                  "index", cwd=wt))
            edits = (("unstaged", " M", None), ("staged", "M ", None),
                     ("assume-unchanged", "", "--assume-unchanged"),
                     ("skip-worktree", "", "--skip-worktree"),
                     ("core.ignoreStat=true", "", "--assume-unchanged"))
            for edit, status, flag in edits:
                with self.subTest(mode=mode, edit=edit):
                    if status:
                        content = b"edit after approval\n"
                        edited.write_bytes(content)
                    else:
                        content = edit_preserving_stat(wt, edited, flag)
                    if edit == "staged":
                        sh("git", "add", edited.name, cwd=wt)
                    before = refs(info)
                    state = (d / "state.json").read_bytes()
                    ledger = (d / "ledger.jsonl").read_bytes()
                    index_bytes = index.read_bytes()
                    due = self.run_cli("next", "demo", "--json")
                    ignore_stat = edit == "core.ignoreStat=true"
                    if ignore_stat:
                        sh("git", "config", "core.ignoreStat", "true", cwd=wt)
                    try:
                        code, out = self.run_cli("land", "demo", mode, sha, "--friction", "edit")
                    finally:
                        if ignore_stat:
                            sh("git", "config", "core.ignoreStat", "false", cwd=wt)
                    self.assertEqual(code, 1, out)
                    self.assertIn("worktree has tracked changes", out)
                    self.assertIn("Commit or stash", out)
                    self.assertIn(str(wt), out)
                    self.assertEqual(index.read_bytes(), index_bytes)
                    self.assertEqual(edited.read_bytes(), content)
                    observed = subprocess.check_output(
                        ["git", "--no-optional-locks", "status", "--porcelain=v1"], cwd=wt)
                    self.assertEqual(observed, f"{status} {edited.name}\n".encode()
                                     if status else b"")
                    self.assertEqual((d / "state.json").read_bytes(), state)
                    self.assertEqual(self.phase_state(d, mode)["status"], "running")
                    self.assertEqual((d / "ledger.jsonl").read_bytes(), ledger)
                    self.assertEqual(refs(info), before)
                    self.assertEqual(self.run_cli("next", "demo", "--json"), due)
                    edit_name = edit if status else f"{edit} (same size and mtime)"
                    evidence.append(f"{mode} {edit_name}: land={code}, running, "
                                    "index, file, refs, state, ledger and next action preserved")
                    if not status:
                        sh("git", "update-index", f"--no-{flag[2:]}", edited.name, cwd=wt)
                    sh("git", "restore", "--staged", "--worktree", edited.name, cwd=wt)
            land_retained(mode, info, wt, sha)

            with self.subTest(mode=mode, retention="concurrent"):
                pid = f"{mode}-concurrent"
                info, wt, sha = prepare(pid)
                ignored = wt / "ignored.txt"
                untracked = wt / "untracked.txt"
                tracked = wt / f"{pid}.txt"
                ignored.write_bytes(b"ignored before land\n")
                untracked.write_bytes(b"untracked before land\n")
                check_tracked = quasar.worktree_has_tracked_changes

                def edit_after_preflight(worktree):
                    dirty = check_tracked(worktree)
                    tracked.write_bytes(b"concurrent tracked edit\n")
                    ignored.write_bytes(b"concurrent ignored edit\n")
                    return dirty

                with unittest.mock.patch.object(quasar, "worktree_has_tracked_changes",
                                                side_effect=edit_after_preflight):
                    land_retained(pid, info, wt, sha)
                self.assertEqual(tracked.read_bytes(), b"concurrent tracked edit\n")
                self.assertEqual(ignored.read_bytes(), b"concurrent ignored edit\n")
                self.assertEqual(untracked.read_bytes(), b"untracked before land\n")
                evidence.append(f"{pid}: tracked, ignored and untracked file bytes preserved")

            with self.subTest(mode=mode, sparse_checkout=True):
                pid = f"{mode}-sparse"
                info, wt, sha = prepare(pid)
                sh("git", "sparse-checkout", "set", "--cone", cwd=wt)
                self.assertFalse((wt / "omitted" / "file.txt").exists())
                tracked = wt / f"{pid}.txt"
                index = Path(self.out("git", "rev-parse", "--path-format=absolute", "--git-path",
                                      "index", cwd=wt))
                content = edit_preserving_stat(wt, tracked, "--skip-worktree")
                index_bytes = index.read_bytes()
                state = (d / "state.json").read_bytes()
                ledger = (d / "ledger.jsonl").read_bytes()
                before = refs(info)
                code, out = self.run_cli("land", "demo", pid, sha)
                self.assertEqual(code, 1, out)
                self.assertIn("worktree has tracked changes", out)
                self.assertEqual(index.read_bytes(), index_bytes)
                self.assertEqual(tracked.read_bytes(), content)
                self.assertEqual((d / "state.json").read_bytes(), state)
                self.assertEqual(self.phase_state(d, pid)["status"], "running")
                self.assertEqual((d / "ledger.jsonl").read_bytes(), ledger)
                self.assertEqual(refs(info), before)
                evidence.append(f"{pid}: land={code}, running after a skip-worktree edit "
                                "with the same size and mtime, index, file, state, ledger "
                                "and refs preserved")
                tracked.write_bytes(b"x\n")
                sh("git", "update-index", "--skip-worktree", tracked.name, cwd=wt)
                tracked.unlink()
                code, out = self.run_cli("land", "demo", pid, sha)
                self.assertEqual(code, 1, out)
                self.assertIn("worktree has tracked changes", out)
                self.assertEqual(self.phase_state(d, pid)["status"], "running")
                evidence.append(f"{pid}: land={code}, running after an included path was deleted")
                tracked.write_bytes(b"x\n")
                land_retained(pid, info, wt, sha)
                self.assertFalse((wt / "omitted" / "file.txt").exists())

        for history in review_histories:
            with self.subTest(review_history=history):
                _, wt, source = prepare(history)
                head = source
                if history in ("revoked-source", "legacy-source"):
                    checked_review(history, source, "fail")
                if history == "legacy-source":
                    state_file = d / "state.json"
                    state = json.loads(state_file.read_text())
                    legacy_phase = state["phases"][history]
                    legacy_phase.pop("rejected_shas")
                    legacy_phase["approved_sha"] = source
                    state_file.write_text(json.dumps(state))
                if history in ("rejected-rebase", "revoked-source", "legacy-source"):
                    advance = f"advance-{history}"
                    self.pass_phase(advance, f"{advance}.txt")
                    sh("git", "rebase", "-q", "quasar/demo", cwd=wt)
                    head = self.out("git", "rev-parse", "HEAD", cwd=wt)
                    self.assertNotEqual(head, source)
                    neb = quasar.Nebula("demo")
                    self.assertEqual(quasar.phase_changes(neb, head), quasar.phase_changes(neb, source))
                    code, out = self.run_cli("check", "demo", history)
                    self.assertEqual(code, 0, out)
                if history in ("same-sha", "rejected-rebase"):
                    checked_review(history, head, "fail")
                if history == "unrelated-older":
                    head = self.commit_in(wt, "newer.txt")
                    checked_review(history, head)
                    checked_review(history, source, "fail")
                code, out = self.run_cli("land", "demo", history, head)
                if history != "unrelated-older":
                    self.assertEqual(code, quasar.EXIT_REVIEW, out)
                    self.assertEqual(self.phase_state(d, history)["status"], "running")
                    evidence.append(f"{history}: land={code}, running after failed review")
                    checked_review(history, head)
                    code, out = self.run_cli("land", "demo", history, head)
                self.assertEqual(code, 0, out)
                self.assertEqual(self.phase_state(d, history)["status"], "passed")
                self.assertTrue(wt.is_dir())
                retained = f"worktree retained at {wt}"
                self.assertIn(retained, out.splitlines())
                evidence.append(f"{history}: land={code}, passed with the head's successful review, " +
                                retained.replace(str(wt), "<phase-worktree>"))

        proof = "\n".join(evidence)
        self.assertNotIn(self.tmp.name, proof)
        self.assertNotIn(str(Path(self.tmp.name).resolve()), proof)
        print(proof)

    def branch_head(self, branch):
        return subprocess.run(["git", "rev-parse", branch], cwd=self.repo, capture_output=True,
                              text=True, check=True).stdout.strip()

    def test_audit_restart_after_explicit_cleanup(self):
        def cli(*argv, expected=0):
            code, out = self.run_cli(*argv)
            self.assertEqual(code, expected, out)
            return out

        def next_action(name, pid):
            return next(a for a in json.loads(cli("next", name, "--json")) if a["phase"] == pid)

        @contextlib.contextmanager
        def failing_checkout(d):
            hooks = d / "fixture-hooks"
            hooks.mkdir()
            hook = hooks / "post-checkout"
            hook.write_text("#!/bin/sh\nexit 1\n")
            hook.chmod(0o755)
            self.out("git", "config", "core.hooksPath", str(hooks))
            try:
                yield
            finally:
                self.out("git", "config", "--unset", "core.hooksPath")

        evidence = []
        for outcome in ("pass", "behind"):
            with self.subTest(outcome=outcome):
                d = self.write_nebula([phase("build"), phase("advance"), phase("advance-again"),
                                       phase("probe", lands="false")], outcome)
                info = self.start("build", outcome)
                branch, integration = info["branch"], info["nebula_branch"]
                wt = Path(info["worktree"])
                sha = self.commit_in(wt, "build.txt")
                proof_path = d / "proofs" / "build.md"
                review_path = d / "reviews" / "build" / "001.md"
                review_report = d / "fixture-review.md"
                review_report.write_text("Synthetic passing review.\n")
                for _ in range(quasar.REVIEW_CAP - 1):
                    cli("review", outcome, "build", sha, "fail")
                cli("check", outcome, "build")
                cli("review", outcome, "build", sha, "pass", "--report", str(review_report))
                proof = proof_path.read_bytes()
                report = review_path.read_bytes()
                tip = self.pass_phase("advance", "advance.txt", name=outcome)
                self.pass_phase("probe", "probe.txt", name=outcome)
                if outcome == "behind":
                    cli("land", outcome, "build", sha, expected=quasar.EXIT_BEHIND)
                self.assertEqual(next_action(outcome, "build")["action"],
                                 "land" if outcome == "pass" else "rebase")

                passed = {pid: self.phase_state(d, pid) for pid in ("advance", "probe")}
                cli("clean", outcome)
                self.assertFalse(wt.exists())
                self.assertEqual(self.branch_head(branch), sha)
                self.assertEqual(self.phase_state(d, "build")["branch"], branch)
                self.assertNotIn("cleaned_branch", self.phase_state(d, "build"))
                cli("clean", outcome, "--all")
                self.assertTrue(all(not quasar.branch_exists(self.repo, saved["branch"])
                                    for saved in passed.values()))
                for pid, saved in passed.items():
                    self.assertEqual(self.phase_state(d, pid), saved)
                entry, = json.loads(cli("stack", outcome))["entries"]
                self.assertEqual((entry["branch"], entry["commit"]),
                                 (passed["advance"]["branch"], tip))
                self.assertIn(passed["probe"]["commit"][:10], cli("status", outcome))
                self.assertFalse(quasar.branch_exists(self.repo, branch))
                self.assertEqual(self.phase_state(d, "build")["cleaned_branch"], branch)

                if outcome == "pass":
                    cli("set", outcome, "build", "pending")
                    self.assertEqual(next_action(outcome, "build")["action"], "start")
                self.out("git", "branch", branch, sha)
                self.assertIn("conflicting ref", cli("start", outcome, "build", expected=1))
                self.assertEqual(self.branch_head(branch), sha)
                self.out("git", "branch", "-D", branch)
                if outcome == "behind":
                    before = (d / "state.json").read_bytes()
                    obstruction = f"{branch}/nested"
                    self.out("git", "branch", obstruction, sha)
                    self.assertIn("git update-ref", cli("start", outcome, "build", expected=1))
                    self.assertEqual((d / "state.json").read_bytes(), before)
                    self.assertEqual(proof_path.read_bytes(), proof)
                    self.assertEqual(quasar.round_files(proof_path.parent / "build"), [])
                    self.out("git", "branch", "-D", obstruction)
                    evidence.append("Failed ref creation left the saved state and active proof intact")

                    ledger = quasar._ledger()
                    events = ledger.read_ledger(d)
                    with failing_checkout(d):
                        self.assertIn("Worktree retained",
                                      cli("start", outcome, "build", expected=1))
                    self.assertEqual(ledger.read_ledger(d), events)
                    self.assertEqual(self.branch_head(branch), tip)
                    retained = self.phase_state(d, "build")
                    self.assertEqual((retained["status"], retained["branch"]), ("pending", branch))
                    self.assertIn("restart is pending", cli("check", outcome, "build", expected=1))
                    self.assertEqual(next_action(outcome, "build")["action"], "start")
                    self.assertEqual(ledger.read_ledger(d), events)
                    evidence.append("Failed direct restart retained the branch and scheduled a retry before checks")
                restarted = json.loads(cli("start", outcome, "build"))
                self.assertEqual(restarted["branch"], branch)
                self.assertEqual(self.branch_head(branch), tip)
                self.assertEqual(self.branch_head(integration), tip)
                self.assertFalse((wt / "build.txt").exists())
                state = self.phase_state(d, "build")
                for key in ("checked_sha", "proof_hash", "approved_sha", "commit", "cleaned_branch",
                            "restart_pending"):
                    self.assertNotIn(key, state)
                self.assertTrue(state["review_stale"])
                self.assertEqual(state["fails_since_start"], quasar.REVIEW_CAP - 1)
                self.assertEqual(proof_path.read_bytes(), proof)
                self.assertEqual(review_path.read_bytes(), report)

                new_sha = self.commit_in(wt, "build.txt")
                self.assertIn("run `check` first", cli("land", outcome, "build", new_sha, expected=1))
                if outcome == "behind":
                    tip = self.pass_phase("advance-again", "advance-again.txt", name=outcome)
                    cli("land", outcome, "build", new_sha, expected=quasar.EXIT_BEHIND)
                    self.assertEqual(next_action(outcome, "build")["action"], "rebase")
                    self.out("git", "rebase", quasar.branch_ref(integration), cwd=wt)
                    new_sha = self.branch_head(branch)
                    evidence.append("An early land and rebase after restart still required fresh review")
                cli("check", outcome, "build")
                self.assertNotEqual(proof_path.read_bytes(), proof)
                self.assertEqual((proof_path.parent / "build" / "000.md").read_bytes(), proof)
                action = next_action(outcome, "build")
                self.assertEqual((action["action"], action["sha"]), ("review", new_sha))
                self.assertIn("has not been approved",
                              cli("land", outcome, "build", new_sha, expected=quasar.EXIT_REVIEW))
                cli("review", outcome, "build", new_sha, "fail", expected=quasar.EXIT_CAP)
                self.assertEqual(next_action(outcome, "build")["action"], "review-cap")
                self.assertEqual(self.branch_head(integration), tip)
                evidence.append(f"After {outcome}: restarted at integration tip, recomputed proof, "
                                "required a new review, and retained the old proof, review cap, and passed metadata")

                cli("clean", outcome)
                self.out("git", "branch", "-D", branch)
                cli("clean", outcome, "--all")
                cli("set", outcome, "build", "pending")
                self.assertIn("restore it from the last known phase commit",
                              cli("start", outcome, "build", expected=1))
                self.assertNotIn("cleaned_branch", self.phase_state(d, "build"))
        evidence.append("Later out-of-band deletion refused even after another explicit cleanup")

        for change in ("phase", "shared"):
            with self.subTest(change=change):
                name = f"changed-{change}"
                d = self.write_nebula([phase("build")], name)
                info = self.start("build", name)
                sha = self.commit_in(info["worktree"], "abandoned.txt")
                for _ in range(quasar.REVIEW_CAP - 1):
                    cli("review", name, "build", sha, "fail")
                accepted = self.phase_state(d, "build")
                if change == "phase":
                    spec = d / "phases" / "01-build.md"
                    spec.write_text(phase("build", done="- revised fixture criterion"))
                else:
                    (d / "nebula.md").write_text(NEBULA_MD.replace(
                        "Demonstrate the scheduler.", "Demonstrate the revised scheduler."))
                cli("clean", name, "--all")
                with failing_checkout(d):
                    self.assertIn("Worktree retained", cli("start", name, "build", expected=1))
                pending = self.phase_state(d, "build")
                for key in ("spec_hash", "nebula_hash", "fails_since_start", "rejected_shas"):
                    self.assertEqual(pending[key], accepted[key])
                self.assertEqual(next_action(name, "build")["action"], "start")

                restarted = self.start("build", name)
                new_sha = self.commit_in(restarted["worktree"], "fresh.txt")
                cli("check", name, "build")
                self.assertEqual(next_action(name, "build")["action"], "review")
                for count in range(1, quasar.REVIEW_CAP + 1):
                    capped = count == quasar.REVIEW_CAP
                    cli("review", name, "build", new_sha, "fail",
                        expected=quasar.EXIT_CAP if capped else 0)
                    self.assertEqual(self.phase_state(d, "build")["fails_since_start"], count)
                    self.assertEqual(next_action(name, "build")["action"],
                                     "review-cap" if capped else "fix")
                evidence.append(f"After a {change} spec edit and checkout retry, CLI and scheduler agreed "
                                "on every failed review through the new cap")

        name = "retry-dependency"
        d = self.write_nebula([phase("build")], name)
        info = self.start("build", name)
        cli("clean", name, "--all")
        with failing_checkout(d):
            self.assertIn("Worktree retained", cli("start", name, "build", expected=1))
        wt = Path(info["worktree"])
        retained = self.phase_state(d, "build")
        head = self.branch_head(info["branch"])
        marker = wt / "retained.txt"
        marker.write_text("Retained checkout fixture.\n")
        (d / "phases" / "01-build.md").write_text(phase("build", ["prerequisite"]))
        (d / "phases" / "02-prerequisite.md").write_text(phase("prerequisite"))
        blocked = next_action(name, "build")
        self.assertEqual(blocked["action"], "blocked")
        self.assertIn("prerequisite", blocked["say"])
        self.assertIn("depends on phases that have not passed",
                      cli("start", name, "build", expected=1))
        evidence.append("Retained checkout retry reported blocked after an unfinished prerequisite was added")
        self.pass_phase("prerequisite", "prerequisite.txt", name=name)
        self.assertEqual(next_action(name, "build")["action"], "start")
        self.assertEqual(self.phase_state(d, "build"), retained)
        self.assertEqual(self.branch_head(info["branch"]), head)
        self.assertEqual(self.out("git", "symbolic-ref", "HEAD", cwd=wt), quasar.branch_ref(info["branch"]))
        self.assertEqual(marker.read_text(), "Retained checkout fixture.\n")
        evidence.append("After the prerequisite passed, next reported start with the retained branch and worktree intact")
        restarted = self.start("build", name)
        self.assertEqual((restarted["branch"], restarted["worktree"]), (info["branch"], info["worktree"]))

        d = self.write_nebula([phase("build")], "failed-delete")
        info = self.start("build", "failed-delete")
        branch = info["branch"]
        self.out("git", "worktree", "lock", info["worktree"])
        self.assertIn("git branch -D", cli("clean", "failed-delete", "--all"))
        self.assertNotIn("cleaned_branch", self.phase_state(d, "build"))
        self.assertTrue(quasar.branch_exists(self.repo, branch))
        self.out("git", "worktree", "unlock", info["worktree"])
        evidence.append("Locked worktree prevented deletion and granted no restart authorization")

        proof = "\n".join(evidence)
        self.assertNotIn(self.tmp.name, proof)
        self.assertNotIn(str(Path(self.tmp.name).resolve()), proof)
        print(proof)

    def test_audit_branch_isolation(self):
        for first, second in (("alpha--build", "alpha"), ("beta", "beta--build")):
            with self.subTest(first=first):
                self.write_nebula([phase("build")], first)
                self.write_nebula([phase("build")], second)
                sha = self.pass_phase("build", "private-to-first.txt", name=first)
                other = self.start("build", second)
                self.assertEqual(self.branch_head(other["branch"]), self.branch_head("main"))
                self.assertNotEqual(self.branch_head(other["branch"]), sha)
                self.assertFalse(Path(other["worktree"], "private-to-first.txt").exists())
                name = min(first, second, key=len)
                branch = quasar.Nebula(name).load_state()["phases"]["build"]["branch"]
                integration = f"quasar/{name}--build"
                self.assertNotEqual(branch, integration)
                print(f"Started {first} before {second}: {integration} and {branch}; no inherited commits")

        pairs = [("gamma--stage", "build"), ("gamma", "stage--build")]
        branches = []
        for name, pid in pairs:
            self.write_nebula([phase(pid)], name)
            info = self.start(pid, name)
            branches.append(info["branch"])
            self.assertEqual(self.branch_head(info["branch"]), self.branch_head("main"))
            self.assertFalse(Path(info["worktree"], "first.txt").exists())
            self.commit_in(info["worktree"], "first.txt")
        self.assertNotEqual(*branches)
        print(f"Repeated hyphens: {', '.join(branches)}; no inherited commits")

        self.write_nebula([phase("build")], "legacy")
        neb = quasar.Nebula("legacy")
        legacy = "quasar/legacy--build"
        main = self.branch_head("main")
        self.out("git", "branch", neb.branch, main)
        fixture = Path(self.tmp.name).resolve() / "legacy-fixture"
        self.out("git", "worktree", "add", "-b", legacy, str(fixture), main)
        original = self.commit_in(fixture, "recorded.txt")
        self.out("git", "worktree", "remove", str(fixture))
        state = neb.load_state()
        state.update(base="main", base_sha=main)
        state["phases"]["build"] = {"status": "running", "branch": legacy}
        neb.save_state(state)
        self.assertEqual(self.run_cli("set", "legacy", "build", "pending")[0], 0)
        info = self.start("build", "legacy")
        self.assertEqual(info["branch"], legacy)
        self.assertEqual(self.branch_head(legacy), original)
        self.assertIn(legacy, self.run_cli("status", "legacy")[1])
        print(f"Legacy resume: {legacy} retained its original commit")

        def refuse(command, diagnostic):
            before = [self.out("git", "show-ref"), self.out("git", "worktree", "list", "--porcelain")]
            states = {p: p.read_bytes() for p in neb.dir.parent.glob("*/state.json")}
            code, out = self.run_cli(*command)
            self.assertEqual(code, 1, out)
            self.assertIn(diagnostic, out)
            self.assertEqual(before, [self.out("git", "show-ref"),
                                      self.out("git", "worktree", "list", "--porcelain")])
            self.assertEqual(states, {p: p.read_bytes() for p in neb.dir.parent.glob("*/state.json")})

        self.write_nebula([phase("next")], "legacy--build")
        other_neb = quasar.Nebula("legacy--build")
        refuse(("start", other_neb.name, "next"), "conflicting ownership")
        self.assertEqual(self.run_cli("check", "legacy", "build")[0], 0)
        self.assertEqual(self.run_cli("review", "legacy", "build", original, "pass")[0], 0)
        legacy_state = neb.load_state()
        neb.state_path.unlink()
        other_state = other_neb.load_state()
        other_state.update(base="main", base_sha=main)
        other_neb.save_state(other_state)
        independent = self.start("next", other_neb.name)
        next_sha = self.commit_in(independent["worktree"], "independent.txt")
        self.assertEqual(self.run_cli("check", other_neb.name, "next")[0], 0)
        self.assertEqual(self.run_cli("review", other_neb.name, "next", next_sha, "pass")[0], 0)
        neb.save_state(legacy_state)

        for name, pid, head in (("legacy", "build", original), (other_neb.name, "next", next_sha)):
            with self.subTest(claimant=name):
                refuse(("start", name, pid), "conflicting ownership")
                refuse(("land", name, pid, head), "conflicting ownership")
                refuse(("clean", name), "conflicting ownership")
                refuse(("clean", name, "--all"), "conflicting ownership")
        other_neb.state_path.unlink()
        print("Both conflicting owners refused start, land, and cleanup with refs, worktrees, and state intact")

        for name, obstruction in (("prefix", "quasar-phases/prefix"),
                                  ("descendant", "quasar-phases/descendant/build/nested")):
            with self.subTest(obstruction=obstruction):
                self.write_nebula([phase("build")], name)
                self.out("git", "branch", obstruction, main)
                refuse(("start", name, "build"), obstruction)
                self.out("git", "branch", "-D", obstruction)
                info = self.start("build", name)
                self.assertEqual(self.branch_head(info["branch"]), main)
        print("Prefix and descendant phase ref obstructions left refs and state intact; both starts retried")

        failed_dir = self.write_nebula([phase("build")], "checkout-failure")
        blocked_parent = failed_dir / "worktrees"
        blocked_parent.write_text("fixture obstruction\n")
        refuse(("start", "checkout-failure", "build"), "git worktree add")
        blocked_parent.unlink()
        self.start("build", "checkout-failure")
        print("Failed checkout with no attached worktree rolled back the new refs; restart succeeded")

        hooks = Path(self.tmp.name).resolve() / "hooks"
        hooks.mkdir()
        hook = hooks / "post-checkout"
        hook.write_text("#!/bin/sh\necho saved > hook-output.txt\nexit 1\n")
        hook.chmod(0o755)
        ignore = Path(self.tmp.name).resolve() / "excludes"
        ignore.write_text("hook-output.txt\n")
        self.out("git", "config", "core.excludesFile", str(ignore))
        self.out("git", "config", "core.hooksPath", str(hooks))
        ignored_dir = self.write_nebula([phase("build")], "ignored-checkout-failure")
        code, out = self.run_cli("start", "ignored-checkout-failure", "build")
        self.assertEqual(code, 1, out)
        self.assertIn("Worktree retained", out)
        hook.unlink()
        saved = self.phase_state(ignored_dir, "build")
        self.assertFalse(any(event.get("event") == "start"
                             for event in quasar._ledger().read_ledger(ignored_dir)))
        self.assertEqual(self.out("git", "check-ignore", "hook-output.txt", cwd=saved["worktree"]),
                         "hook-output.txt")
        self.assertEqual(Path(saved["worktree"], "hook-output.txt").read_text(), "saved\n")
        self.assertEqual(self.branch_head(saved["branch"]), main)
        self.assertEqual(self.branch_head("quasar/ignored-checkout-failure"), main)
        retried = self.start("build", "ignored-checkout-failure")
        self.assertEqual(retried["branch"], saved["branch"])
        self.assertEqual(retried["worktree"], saved["worktree"])
        self.assertEqual(Path(retried["worktree"], "hook-output.txt").read_text(), "saved\n")
        print("Failing checkout hook retained ignored output and both ownership records; restart succeeded")

        orphan_dir = self.write_nebula([phase("build")], "orphan")
        self.assertEqual(self.run_cli("set", "orphan", "build", "running")[0], 0)
        expected_refs = ("quasar/orphan--build", quasar.Nebula("orphan").phase_branch("build"),
                         "quasar/orphan")
        for ref in expected_refs:
            with self.subTest(ref=ref):
                self.out("git", "branch", ref, main)
                refuse(("start", "orphan", "build"), "no recorded owner")
                self.out("git", "branch", "-D", ref)
        fresh = self.start("build", "orphan")
        self.assertEqual(self.phase_state(orphan_dir, "build")["branch"], fresh["branch"])
        self.assertEqual(self.run_cli("clean", "orphan")[0], 0)
        self.out("git", "branch", "-D", fresh["branch"])
        refuse(("start", "orphan", "build"), f"recorded phase branch {fresh['branch']} is missing")
        print("Unowned refs and a missing active ref refused with refs, worktrees, and state intact")

        for command in (("land", "legacy", "build", original), ("clean", "legacy", "--all")):
            code, out = self.run_cli(*command)
            self.assertEqual(code, 0, out)
        self.assertFalse(quasar.branch_exists(self.repo, legacy))
        code, out = self.run_cli("stack", "legacy")
        self.assertEqual(code, 0, out)
        entry, = json.loads(out)["entries"]
        self.assertEqual((entry["branch"], entry["commit"]), (legacy, original))
        code, out = self.run_cli("summary", "legacy", "--phase", "build")
        self.assertEqual(code, 0, out)
        self.assertIn(f"`{legacy}`", out)
        self.assertIn(f"Commit: `{original}`", out)
        code, out = self.run_cli("summary", "legacy")
        self.assertEqual(code, 0, out)
        self.assertIn(f"`{legacy}` at `{original[:10]}`", out)
        print(f"After cleanup removed {legacy}, stack and summary used its recorded branch and commit")

        self.write_nebula([phase("build"), phase("next", ["build"])], "tagged")
        tagged_neb = quasar.Nebula("tagged")
        tagged_branch = tagged_neb.phase_branch("build")
        for branch in (tagged_neb.branch, tagged_branch):
            self.out("git", "tag", branch, main)
        info = self.start("build", "tagged")
        self.assertEqual(info["branch"], tagged_branch)
        sha = self.commit_in(info["worktree"], "build.txt")
        self.assertEqual(self.run_cli("clean", "tagged")[0], 0)
        self.assertFalse(Path(info["worktree"]).exists())
        resumed = self.start("build", "tagged")
        self.assertEqual(self.out("git", "symbolic-ref", "HEAD", cwd=resumed["worktree"]),
                         f"refs/heads/{tagged_branch}")
        self.assertEqual(self.out("git", "rev-parse", "HEAD", cwd=resumed["worktree"]), sha)
        for command in (("check", "tagged", "build"), ("review", "tagged", "build", tagged_branch, "pass"),
                        ("land", "tagged", "build", tagged_branch)):
            code, out = self.run_cli(*command)
            self.assertEqual(code, 0, out)
        following = self.start("next", "tagged")
        self.assertTrue(Path(following["worktree"], "build.txt").is_file())
        self.assertEqual(self.branch_head(f"refs/heads/{tagged_neb.branch}"), sha)
        next_sha = self.pass_phase("next", "next.txt", name="tagged")
        self.assertEqual(self.branch_head(f"refs/heads/{tagged_neb.branch}"), next_sha)
        self.write_nebula([phase("build")], "linked")
        code, out = self.run_cli("start", "linked", "build", "--base", tagged_neb.branch)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.branch_head(json.loads(out)["branch"]), next_sha)
        for branch in (tagged_neb.branch, tagged_branch):
            self.assertEqual(self.branch_head(f"refs/tags/{branch}"), main)
        print("Same-name tags left untouched: phase resumed on its branch, landed, and seeded the next phase")

        remote = Path(self.tmp.name).resolve() / "remote.git"
        self.out("git", "init", "--bare", str(remote))
        self.out("git", "remote", "add", "origin", str(remote))
        code, out = self.run_cli("stack", "tagged")
        self.assertEqual(code, 0, out)
        stack = json.loads(out)
        heads = {f"refs/heads/{entry['branch']}": entry["commit"] for entry in stack["entries"]}
        self.out("git", "push", "-u", "origin", *heads)
        integration = f"refs/heads/{stack['nebula_branch']}"
        self.out("git", "push", "-u", "origin", integration)
        heads[integration] = next_sha
        remote_refs = self.out("git", f"--git-dir={remote}", "for-each-ref", "--format=%(refname) %(objectname)")
        self.assertEqual(dict(line.split() for line in remote_refs.splitlines()), heads)
        print("Qualified stacked and single pushes published exactly the recorded branches to a bare remote")

        separated = Path(self.tmp.name).resolve() / "separate-git-data"
        self.out("git", "init", f"--separate-git-dir={separated}")
        self.write_nebula([phase("build")], "separate")
        first = self.start("build", "separate")
        sha = self.commit_in(first["worktree"], "separate.txt")
        resumed = self.start("build", "separate")
        self.assertEqual((resumed["branch"], resumed["worktree"]), (first["branch"], first["worktree"]))
        self.assertEqual(self.out("git", "rev-parse", "HEAD", cwd=resumed["worktree"]), sha)
        print("Separate Git directory: resumed the existing attached worktree at its original commit")



    def test_a_phase_that_does_not_land_passes_without_changing_the_nebula_branch(self):
        d = self.write_nebula([phase("feature"), phase("smoke", ["feature"], lands="false")])
        feature_sha = self.pass_phase("feature", "feature.txt")
        smoke_sha = self.pass_phase("smoke", "smoke.sh", note="smoke test passed")
        self.assertEqual(self.branch_head("quasar/demo"), feature_sha)
        self.assertEqual(self.branch_head(self.phase_state(d, "smoke")["branch"]), smoke_sha)   # kept locally
        code, out = self.run_cli("status", "demo")
        self.assertRegex(out, r"smoke\s+passed\s+deps: feature  does not land")

    def test_a_phase_that_does_not_land_needs_the_same_check_and_approval(self):
        self.write_nebula([phase("smoke", checks=["test -f smoke.sh"], lands="false")])
        info = self.start("smoke")
        self.assertIs(info["lands"], False)
        sha = self.commit_in(info["worktree"], "notes.txt")
        code, out = self.run_cli("land", "demo", "smoke", sha)
        self.assertEqual(code, 1)
        self.assertIn("checks and proof have not passed", out)
        code, out = self.run_cli("review", "demo", "smoke", sha, "pass")
        self.assertEqual(code, 1)
        self.assertIn("checks and proof have not passed", out)
        sha = self.commit_in(info["worktree"], "smoke.sh")
        self.assertEqual(self.run_cli("check", "demo", "smoke")[0], 0)
        self.assertEqual(self.run_cli("land", "demo", "smoke", sha)[0], quasar.EXIT_REVIEW)

    def test_a_phase_that_does_not_land_never_needs_a_rebase(self):
        self.write_nebula([phase("a"), phase("smoke", lands="false")])
        smoke = self.start("smoke")
        self.pass_phase("a", "a.txt")          # the nebula branch moves on meanwhile
        sha = self.commit_in(smoke["worktree"], "smoke.sh")
        self.assertEqual(self.run_cli("check", "demo", "smoke")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "smoke", sha, "pass")[0], 0)
        code, out = self.run_cli("land", "demo", "smoke", sha)
        self.assertEqual(code, 0, out)
        self.assertIn("passed without landing", out)

    def test_phases_waiting_on_one_that_does_not_land_become_ready_but_get_none_of_its_files(self):
        self.write_nebula([phase("dry-run", lands="false"), phase("cleanup", ["dry-run"])])
        self.pass_phase("dry-run", "migrate.py")
        self.assertEqual(self.run_cli("ready", "demo")[1].split(), ["cleanup"])
        info = self.start("cleanup")
        self.assertFalse(Path(info["worktree"], "migrate.py").exists())

    def test_the_stack_leaves_out_phases_that_did_not_land(self):
        d = self.write_nebula([phase("a"), phase("smoke", ["a"], lands="false"), phase("b", ["a"])])
        self.pass_phase("a", "a.txt")
        self.pass_phase("smoke", "smoke.sh")
        self.pass_phase("b", "b.txt")
        stack = json.loads(self.run_cli("stack", "demo")[1])
        self.assertEqual([(e["phase"], e["base"]) for e in stack["entries"]],
                         [("a", "main"), ("b", self.phase_state(d, 'a')['branch'])])
        self.assertEqual(stack["not_landed"], ["smoke"])
        self.assertEqual(stack["unfinished"], [])

    def test_proof_of_a_phase_that_did_not_land_is_shown_in_the_pr_of_the_phase_it_tested(self):
        d = self.write_nebula([phase("a"), phase("b", ["a"]),
                           phase("smoke", ["a"], lands="false", proof=("echo smoke-ok",))])
        self.pass_phase("a", "a.txt")
        self.pass_phase("b", "b.txt")
        self.pass_phase("smoke", "smoke.sh")
        code, out = self.run_cli("summary", "demo", "--phase", "a")
        self.assertEqual(code, 0, out)
        self.assertIn("### Also run, not merged", out)
        self.assertIn("Phase smoke (<code>smoke</code>)", out)
        self.assertIn("smoke-ok", out)
        self.assertNotIn(self.phase_state(d, 'smoke')['branch'], out)                   # not part of the stack
        self.assertNotIn("smoke-ok", self.run_cli("summary", "demo", "--phase", "b")[1])
        code, out = self.run_cli("summary", "demo", "--phase", "smoke")
        self.assertEqual(code, 1)
        self.assertIn("passed without landing, so it has no pull request", out)

    def test_single_pr_body_says_which_phases_did_not_land(self):
        d = self.write_nebula([phase("a"), phase("smoke", ["a"], lands="false", proof=("echo smoke-ok",))])
        self.pass_phase("a", "a.txt")
        self.pass_phase("smoke", "smoke.sh")
        code, out = self.run_cli("summary", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("- [x] **Phase smoke** (`smoke`) (run for its proof; its code is not in "
                      "this pull request)", out)
        self.assertIn("smoke-ok", out)

    def test_lands_must_be_true_or_false(self):
        self.write_nebula([phase("a", lands="sometimes")])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1)
        self.assertIn("'lands' must be true or false", out)

    def test_review_document_marks_phases_that_do_not_land(self):
        self.write_nebula([phase("a"), phase("smoke", ["a"], lands="false")])
        out = self.run_cli("render", "demo")[1]
        self.assertIn("| 2 | Phase smoke (`smoke`) | `a` | Pending, does not land |", out)
        self.assertIn("| 1 | Phase a (`a`) | none | Pending |", out)

    def test_stack_follows_merge_order(self):
        # c is listed first but depends on nothing; b merges before a.
        d = self.write_nebula([phase("c"), phase("b"), phase("a", ["b"])])
        sha_b = self.pass_phase("b", "b.txt", note="b exists")
        sha_c = self.pass_phase("c", "c.txt")
        sha_a = self.pass_phase("a", "a.txt")
        code, out = self.run_cli("stack", "demo")
        self.assertEqual(code, 0, out)
        stack = json.loads(out)
        self.assertEqual(stack["mode"], "stacked")
        self.assertEqual(stack["unfinished"], [])
        rows = [(e["phase"], e["base"], e["branch"]) for e in stack["entries"]]
        self.assertEqual(rows, [
            ("b", "main", self.phase_state(d, 'b')['branch']),
            ("c", self.phase_state(d, 'b')['branch'], self.phase_state(d, 'c')['branch']),
            ("a", self.phase_state(d, 'c')['branch'], self.phase_state(d, 'a')['branch']),
        ])
        self.assertEqual([e["commit"] for e in stack["entries"]][0], sha_b)
        self.assertNotEqual(sha_c, sha_a)

    def test_phase_pr_body(self):
        d = self.write_nebula([phase("a"), phase("b", ["a"])])
        self.pass_phase("a", "a.txt", note="a.txt now exists")
        self.pass_phase("b", "b.txt")
        code, out = self.run_cli("summary", "demo", "--phase", "b")
        self.assertEqual(code, 0, out)
        self.assertIn("Part 2 of 2 of **Demo nebula**", out)
        self.assertIn("### Done when", out)
        self.assertIn(f"**`{self.phase_state(d, 'b')['branch']}`: Phase b (this PR)**", out)
        self.assertIn(f"Base: `{self.phase_state(d, 'a')['branch']}`", out)
        code, out = self.run_cli("summary", "demo", "--phase", "a")
        self.assertIn("### Handoff\n\na.txt now exists", out)

    def test_stack_detects_moved_branch(self):
        d = self.write_nebula([phase("a")])
        self.pass_phase("a", "a.txt")
        self.assertEqual(self.run_cli("clean", "demo")[0], 0)
        sh("git", "branch", "-f", self.phase_state(d, 'a')['branch'], "main", cwd=self.repo)
        code, out = self.run_cli("stack", "demo")
        self.assertEqual(code, 1)
        self.assertIn("moved after a passed", out)

    def test_pr_mode_is_validated(self):
        d = self.write_nebula([phase("a")])
        (d / "nebula.md").write_text(NEBULA_MD.replace("title: Demo nebula", "title: Demo nebula\npr: weekly"))
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1)
        self.assertIn("'pr' must be one of", out)

    def test_pr_shape_accepts_stacked_single_and_none(self):
        self.assertEqual(quasar.PR_MODES, ("stacked", "single", "none"))
        d = self.write_nebula([phase("a")])
        for mode in quasar.PR_MODES:
            with self.subTest(mode=mode):
                self.set_nebula(d, f"pr: {mode}")
                code, out = self.run_cli("validate", "demo")
                self.assertEqual(code, 0, out)

    def pr_shape_outputs(self, d, mode, *argv):
        """Output of `quasar <argv>` with `pr:` set to `mode` (None: no pr key)."""
        self.set_nebula(d, f"pr: {mode}" if mode else "")
        code, out = self.run_cli(*argv)
        self.assertEqual(code, 0, out)
        return out

    def test_pr_shape_none_stack_names_the_branch_and_has_no_entries(self):
        d = self.write_nebula([phase("a"), phase("b", ["a"])])
        self.pass_phase("a", "a.txt")
        self.pass_phase("b", "b.txt")
        stacks = {mode: json.loads(self.pr_shape_outputs(d, mode, "stack", "demo"))
                  for mode in (None, "stacked", "single", "none")}
        none = stacks["none"]
        self.assertEqual(none["mode"], "none")
        self.assertEqual(none["entries"], [])
        self.assertEqual(none["nebula_branch"], "quasar/demo")
        self.assertEqual(self.out("git", "show", "quasar/demo:b.txt"), "x")   # the work is on it
        # stacked and single are unchanged: the same entries as with no pr key
        self.assertEqual(stacks[None]["mode"], "stacked")
        self.assertEqual([e["phase"] for e in stacks[None]["entries"]], ["a", "b"])
        for mode in ("stacked", "single"):
            with self.subTest(mode=mode):
                self.assertEqual(stacks[mode], {**stacks[None], "mode": mode})
                self.assertEqual(stacks[mode]["nebula_branch"], "quasar/demo")

    def test_pr_shape_none_summary_is_the_single_body(self):
        d = self.write_nebula([phase("a", proof=("echo proof-a",)), phase("b", ["a"])])
        self.pass_phase("a", "a.txt", note="a.txt exists")
        self.pass_phase("b", "b.txt")
        single = self.pr_shape_outputs(d, "single", "summary", "demo")
        none = self.pr_shape_outputs(d, "none", "summary", "demo")
        self.assertEqual(none, single)
        self.assertIn("## Demo nebula", none)
        self.assertIn("- [x] **Phase a** (`a`): a.txt exists", none)
        self.assertIn("proof-a", none)
        # --phase behaves as today
        today = self.pr_shape_outputs(d, None, "summary", "demo", "--phase", "b")
        self.assertEqual(self.pr_shape_outputs(d, "none", "summary", "demo", "--phase", "b"), today)
        self.assertIn("Part 2 of 2 of **Demo nebula**", today)

    def test_pr_shape_change_does_not_restart_a_running_phase(self):
        d = self.write_nebula([phase("a")])
        neb = quasar.Nebula("demo")
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        before = (neb.nebula_hash(), neb.fingerprint())
        self.set_nebula(d, "pr: none")
        self.assertEqual(neb.nebula_hash(), before[0])
        self.assertNotEqual(neb.fingerprint(), before[1])
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.phase_state(d, "a")["status"], "passed")

    def test_pr_shape_other_frontmatter_change_still_restarts_a_running_phase(self):
        d = self.write_nebula([phase("a")])
        neb = quasar.Nebula("demo")
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        before = neb.nebula_hash()
        self.set_nebula(d, "timeout: 900")
        self.assertNotEqual(neb.nebula_hash(), before)
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 1, out)
        self.assertIn("nebula.md changed after the phase started", out)
        self.assertEqual(self.phase_state(d, "a")["status"], "running")

    def test_pr_shape_clean_all_keeps_the_nebula_branch(self):
        d = self.write_nebula([phase("a")])
        self.set_nebula(d, "pr: none")
        self.pass_phase("a", "a.txt")
        tip = self.out("git", "rev-parse", "quasar/demo")
        self.assertEqual(self.run_cli("clean", "demo", "--all")[0], 0)
        self.assertFalse(quasar.branch_exists(self.repo, self.phase_state(d, "a")["branch"]))
        self.assertEqual(self.out("git", "rev-parse", "quasar/demo"), tip)
        self.assertEqual(self.out("git", "show", "quasar/demo:a.txt"), "x")

    def test_proof_is_required(self):
        self.write_nebula([phase("a", proof=())])
        code, out = self.run_cli("validate", "demo")
        self.assertEqual(code, 1)
        self.assertIn("'proof' needs at least one command", out)

    def test_proof_is_captured_at_the_checked_commit(self):
        d = self.write_nebula([phase("a", proof=["cat a.txt", "printf '\\033[32mgreen\\033[0m'"])])
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt", "hello from a\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)
        proof = (d / "proofs" / "a.md").read_text()
        self.assertIn(f"Commit: `{sha}`", proof)
        self.assertIn("## `cat a.txt`", proof)
        self.assertIn("hello from a", proof)
        self.assertIn("green", proof)
        self.assertNotIn("\x1b", proof)

    def archived_proof_rounds(self, d, pid):
        folder = d / "proofs" / pid
        return {f.relative_to(folder).as_posix(): f.read_bytes()
                for f in folder.rglob("*") if f.is_file()} if folder.is_dir() else {}

    def test_proof_round_archives_every_successful_check_and_keeps_it(self):
        d = self.write_nebula([phase("a", proof=["cat a.txt"])])
        proof_path = d / "proofs" / "a.md"
        wt = self.start("a")["worktree"]

        def check(content, expected=0):
            sha = self.commit_in(wt, "a.txt", content)
            code, out = self.run_cli("check", "demo", "a")
            self.assertEqual(code, expected, out)
            return sha

        def kept(before):
            after = self.archived_proof_rounds(d, "a")
            self.assertLessEqual(before.items(), after.items())
            return after

        sha_a = check("A\n")
        proof_a = proof_path.read_bytes()
        self.assertEqual(self.archived_proof_rounds(d, "a"), {"checks/001.md": proof_a})
        self.assertEqual(self.run_cli("review", "demo", "a", sha_a, "fail")[0], 0)
        sha_b = check("B\n")
        proof_b = proof_path.read_bytes()
        self.assertIn(f"Commit: `{sha_b}`", proof_b.decode())
        archive = self.archived_proof_rounds(d, "a")
        self.assertEqual(archive, {"checks/001.md": proof_a, "checks/002.md": proof_b})
        self.assertEqual(self.phase_state(d, "a")["proof_hash"], hashlib.sha256(proof_b).hexdigest())

        sh("git", "rm", "-q", "a.txt", cwd=wt)
        sh("git", "commit", "-qm", "drop a.txt", cwd=wt)
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 1)
        self.assertEqual(self.archived_proof_rounds(d, "a"), archive)

        for restart in range(2):
            # Each restart archives the previous attempt's proof under its restart index,
            # beside the per-check archive and never over it.
            self.assertEqual(self.run_cli("clean", "demo", "--all")[0], 0)
            archive = kept(archive)
            wt = self.start("a")["worktree"]
            self.assertEqual(self.phase_state(d, "a")["archive_proof"], restart)
            previous = proof_path.read_bytes()
            sha = check(f"restart {restart}\n")
            archive = kept(archive)
            self.assertEqual(archive[f"{restart:03d}.md"], previous)
            self.assertEqual(archive[f"checks/{restart + 3:03d}.md"], proof_path.read_bytes())
        self.assertEqual(len(archive), 6)

        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        self.assertEqual(self.run_cli("land", "demo", "a", sha)[0], 0)
        self.assertEqual(self.run_cli("clean", "demo", "--all")[0], 0)
        self.assertEqual(self.archived_proof_rounds(d, "a"), archive)

    def test_proof_round_does_not_collide_with_restart_archives_written_before(self):
        d = self.write_nebula([phase("a", proof=["cat a.txt"])])
        wt = self.start("a")["worktree"]
        # A folder from before per-check archives: restart archives only, 000.md among them.
        old = {"000.md": b"restart 0\n", "001.md": b"restart 1\n"}
        for name, data in old.items():
            (d / "proofs" / "a").mkdir(parents=True, exist_ok=True)
            (d / "proofs" / "a" / name).write_bytes(data)
        (d / "proofs" / "a.md").write_bytes(b"previous attempt\n")
        state = json.loads((d / "state.json").read_text())
        state["phases"]["a"]["archive_proof"] = 1
        (d / "state.json").write_text(json.dumps(state))
        self.commit_in(wt, "a.txt", "A\n")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.archived_proof_rounds(d, "a"),
                         {**old, "checks/001.md": (d / "proofs" / "a.md").read_bytes()})
        self.assertNotIn("archive_proof", self.phase_state(d, "a"))

    def test_failing_proof_fails_check(self):
        self.write_nebula([phase("a", proof=["cat missing.txt"])])
        self.start("a")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1)
        self.assertIn("FAIL [proof] cat missing.txt", out)

    def test_proof_may_not_change_tracked_files(self):
        self.write_nebula([phase("a", proof=["echo changed > README.md"])])
        self.start("a")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1)
        self.assertIn("changed tracked files", out)

    def test_phase_pr_body_includes_proof(self):
        self.write_nebula([phase("a", proof=["cat a.txt"])])
        self.pass_phase("a", "a.txt")
        code, out = self.run_cli("summary", "demo", "--phase", "a")
        self.assertIn("### Proof", out)
        self.assertIn("#### `cat a.txt`", out)
        self.assertIn("````text\nx\n````", out)
        code, out = self.run_cli("summary", "demo")
        self.assertIn("<details><summary>Proof</summary>", out)

    def test_uncommitted_changes_fail_check(self):
        self.write_nebula([phase("a")])
        info = self.start("a")
        Path(info["worktree"], "README.md").write_text("changed\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1)
        self.assertIn("uncommitted", out)

    def test_land_behind_the_nebula_branch_exits_3_and_counts_a_rebase(self):
        d = self.write_nebula([phase("a"), phase("b")])
        a, b = self.start("a"), self.start("b")
        sha_a = self.commit_in(a["worktree"], "a.txt")
        sha_b = self.commit_in(b["worktree"], "b.txt")
        for pid, sha in (("a", sha_a), ("b", sha_b)):
            self.assertEqual(self.run_cli("check", "demo", pid)[0], 0)
            self.assertEqual(self.run_cli("review", "demo", pid, sha, "pass")[0], 0)
        self.assertEqual(self.run_cli("land", "demo", "a", sha_a)[0], 0)
        code, out = self.run_cli("land", "demo", "b", sha_b)
        self.assertEqual(code, quasar.EXIT_BEHIND)
        self.assertIn("behind", out)
        self.assertEqual(self.phase_state(d, "b")["counts"]["rebases"], 1)
        sh("git", "rebase", "-q", "quasar/demo", cwd=b["worktree"])
        new = self.out("git", "rev-parse", "HEAD", cwd=b["worktree"])
        code, out = self.run_cli("land", "demo", "b", new)
        self.assertEqual(code, 1, out)
        self.assertIn("checks and proof have not passed", out)   # rebased commit is new
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        code, out = self.run_cli("land", "demo", "b", new)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.phase_state(d, "b")["approved_sha"], new)
        log = subprocess.run(["git", "log", "--format=%s", "quasar/demo"], cwd=self.repo,
                             capture_output=True, text=True).stdout
        self.assertIn("add a.txt", log)
        self.assertIn("add b.txt", log)

    def test_editing_spec_mid_run_is_detected(self):
        d = self.write_nebula([phase("a")])
        info = self.start("a")
        spec = d / "phases" / "01-a.md"
        spec.write_text(spec.read_text().replace("- it works", "- it sort of works"))
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1)
        self.assertIn("changed after the phase started", out)
        # the planner accepts a deliberate fix by starting the phase again
        self.assertEqual(self.run_cli("set", "demo", "a", "pending")[0], 0)
        again = self.start("a")
        self.assertEqual(again["worktree"], info["worktree"])
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)

    def test_spec_defect_blocks_readiness(self):
        self.write_nebula([phase("a"), phase("b", ["a"])])
        self.start("a")
        self.run_cli("set", "demo", "a", "spec-defect", "--note", "criteria contradict")
        code, out = self.run_cli("ready", "demo")
        self.assertEqual(out.split(), [])
        code, out = self.run_cli("status", "demo")
        self.assertIn("spec-defect", out)
        self.assertIn("criteria contradict", out)

    def test_set_cannot_mark_passed(self):
        self.write_nebula([phase("a")])
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                quasar.main(["set", "demo", "a", "passed"])

    def test_commands_work_from_inside_a_worktree(self):
        self.write_nebula([phase("a")])
        info = self.start("a")
        os.chdir(info["worktree"])
        code, out = self.run_cli("status", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("running", out)

    # -- regressions: shared state, approvals, exact commits, spec and proof edits

    def cli_command(self, *argv):
        return shlex.join([sys.executable, "-B", str(ROOT / "scripts" / "quasar.py"), *argv])

    def test_check_keeps_changes_other_phases_make_while_it_runs(self):
        # a's check merges b, so b's merge always lands in the middle of a's check.
        d = self.write_nebula([phase("b")])
        b = self.start("b")
        self.write_nebula([phase("b"), phase("a", checks=[
            self.cli_command("land", "demo", "b", b["branch"])])])
        a = self.start("a")
        self.commit_in(a["worktree"], "a.txt")
        sha_b = self.commit_in(b["worktree"], "b.txt")
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "b", sha_b, "pass")[0], 0)
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.phase_state(d, "b")["status"], "passed")
        self.assertEqual(self.phase_state(d, "b")["commit"], sha_b)

    def test_check_result_is_dropped_if_the_phase_changes_while_it_runs(self):
        d = self.write_nebula([phase("a", checks=[
            self.cli_command("set", "demo", "a", "spec-defect")])])
        info = self.start("a")
        self.commit_in(info["worktree"], "a.txt")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1, out)
        self.assertEqual(self.phase_state(d, "a")["status"], "spec-defect")
        self.assertNotIn("checked_sha", self.phase_state(d, "a"))

    def test_commit_added_after_approval_needs_a_review_to_land(self):
        self.write_nebula([phase("a")])
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        new = self.commit_in(info["worktree"], "unreviewed.txt")
        # only the branch head can land, so the approved commit no longer can
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 1, out)
        self.assertIn("not the head", out)
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        code, out = self.run_cli("land", "demo", "a", new)
        self.assertEqual(code, quasar.EXIT_REVIEW, out)
        self.assertIn("differ from those approved", out)
        self.assertEqual(self.run_cli("review", "demo", "a", new, "pass")[0], 0)
        self.assertEqual(self.run_cli("land", "demo", "a", new)[0], 0)

    def test_checks_cannot_use_untracked_files(self):
        self.write_nebula([phase("a", checks=["test -f needed.txt"])])
        info = self.start("a")
        self.commit_in(info["worktree"], "a.txt")
        Path(info["worktree"], "needed.txt").write_text("x\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL [phase] test -f needed.txt", out)

    def test_checks_cannot_use_ignored_files(self):
        self.write_nebula([phase("a", checks=["test -f needed.txt"])])
        info = self.start("a")
        self.commit_in(info["worktree"], ".gitignore", "needed.txt\n")
        Path(info["worktree"], "needed.txt").write_text("x\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL [phase] test -f needed.txt", out)

    def test_proof_cannot_use_untracked_files(self):
        self.write_nebula([phase("a", proof=["cat needed.txt"])])
        info = self.start("a")
        self.commit_in(info["worktree"], "a.txt")
        Path(info["worktree"], "needed.txt").write_text("x\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL [proof] cat needed.txt", out)

    def test_setup_runs_before_checks_in_the_clean_checkout(self):
        d = self.write_nebula([phase("a", checks=["test -f deps/ok"])])
        (d / "nebula.md").write_text(NEBULA_MD.replace(
            "checks:\n", "setup:\n  - mkdir deps && touch deps/ok\nchecks:\n", 1))
        info = self.start("a")
        self.commit_in(info["worktree"], "a.txt")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)
        self.assertFalse(Path(info["worktree"], "deps").exists())

    def test_check_removes_its_temporary_checkout(self):
        self.write_nebula([phase("a", checks=["false"])])
        info = self.start("a")
        self.commit_in(info["worktree"], "a.txt")

        def worktrees():
            return subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=self.repo,
                                  capture_output=True, text=True, check=True).stdout
        before = worktrees()
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 1)
        self.assertEqual(worktrees(), before)

    def test_editing_shared_checks_mid_run_is_detected(self):
        d = self.write_nebula([phase("a")])
        self.start("a")
        md = d / "nebula.md"
        md.write_text(md.read_text().replace("test -f README.md", "true"))
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 1, out)
        self.assertIn("nebula.md changed after the phase started", out)
        # the planner accepts a deliberate fix by starting the phase again
        self.start("a")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)

    def test_adding_a_decision_mid_run_is_allowed(self):
        d = self.write_nebula([phase("a")])
        self.start("a")
        md = d / "nebula.md"
        md.write_text(md.read_text() + "- Another decision.\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)

    def test_accepting_a_spec_fix_clears_the_old_check_and_approval(self):
        d = self.write_nebula([phase("a")])
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        spec = d / "phases" / "01-a.md"
        spec.write_text(spec.read_text().replace("- it works", "- it works twice"))
        self.start("a")
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 1, out)
        self.assertIn("checks and proof have not passed", out)
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, quasar.EXIT_REVIEW, out)
        self.assertIn("has not been approved", out)

    def tamper_with_proof(self, d):
        path = d / "proofs" / "a.md"
        path.write_text(path.read_text() + "invented\n")

    def test_edited_proof_blocks_a_passing_review(self):
        d = self.write_nebula([phase("a")])
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.tamper_with_proof(d)
        code, out = self.run_cli("review", "demo", "a", sha, "pass")
        self.assertEqual(code, 1, out)
        self.assertIn("proof for a", out)

    def test_edited_proof_blocks_land(self):
        d = self.write_nebula([phase("a")])
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        self.tamper_with_proof(d)
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 1, out)
        self.assertIn("proof for a", out)

    def test_edited_proof_blocks_pr_bodies(self):
        d = self.write_nebula([phase("a")])
        self.pass_phase("a", "a.txt")
        self.tamper_with_proof(d)
        for argv in (["summary", "demo", "--phase", "a"], ["summary", "demo"]):
            with self.subTest(argv=argv):
                code, out = self.run_cli(*argv)
                self.assertEqual(code, 1, out)
                self.assertIn("proof for a", out)
                self.assertNotIn("invented", out)

    def land_events(self, d, pid):
        events = [json.loads(line) for line in (d / "ledger.jsonl").read_text().splitlines()]
        return [e for e in events if e["event"] == "land" and e["phase"] == pid]

    def test_land_friction_is_kept_when_a_phase_lands_or_passes_without_landing(self):
        d = self.write_nebula([phase("a"), phase("smoke", ["a"], lands="false"), phase("c")])
        info = self.start("a")
        sha = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        code, out = self.run_cli("land", "demo", "a", sha, "--note", "added a.txt",
                                 "--friction", "the checks took 3 minutes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.phase_state(d, "a")["friction"], "the checks took 3 minutes")
        self.assertEqual(self.phase_state(d, "a")["note"], "added a.txt")
        self.assertEqual([(e["outcome"], e["friction"]) for e in self.land_events(d, "a")],
                         [("landed", "the checks took 3 minutes")])
        info = self.start("smoke")
        sha = self.commit_in(info["worktree"], "smoke.sh")
        self.assertEqual(self.run_cli("check", "demo", "smoke")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "smoke", sha, "pass")[0], 0)
        code, out = self.run_cli("land", "demo", "smoke", sha, "--friction", "none")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.phase_state(d, "smoke")["friction"], "none")
        self.assertEqual([(e["outcome"], e["friction"]) for e in self.land_events(d, "smoke")],
                         [("passed-no-land", "none")])
        self.pass_phase("c", "c.txt")                  # a land without --friction keeps none
        self.assertNotIn("friction", self.phase_state(d, "c"))
        self.assertNotIn("friction", self.land_events(d, "c")[0])

    def test_land_friction_from_a_later_land_replaces_it_after_exit_3(self):
        d = self.write_nebula([phase("a"), phase("b")])
        self.start("a")
        wt = self.start("b")["worktree"]
        sha = self.commit_in(wt, "b.py")
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "b", sha, "pass")[0], 0)
        self.pass_phase("a", "a.txt")
        code, out = self.run_cli("land", "demo", "b", sha, "--friction", "a flaky test")
        self.assertEqual(code, quasar.EXIT_BEHIND, out)
        self.assertEqual(self.phase_state(d, "b")["friction"], "a flaky test")
        sh("git", "rebase", "-q", "quasar/demo", cwd=wt)
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        new = self.out("git", "rev-parse", "HEAD", cwd=wt)
        code, out = self.run_cli("land", "demo", "b", new, "--friction", "a flaky test and a rebase")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.phase_state(d, "b")["friction"], "a flaky test and a rebase")
        self.assertEqual([(e["outcome"], e.get("friction")) for e in self.land_events(d, "b")],
                         [("behind", None), ("landed", "a flaky test and a rebase")])

    def test_land_friction_survives_a_land_without_it_after_exit_4_and_start_clears_it(self):
        d = self.write_nebula([phase("a"), phase("b")])
        wt = self.start("a")["worktree"]
        sha = self.commit_in(wt, "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        code, out = self.run_cli("land", "demo", "a", sha, "--friction", "the spec named a missing file")
        self.assertEqual(code, quasar.EXIT_REVIEW, out)
        self.assertEqual(self.phase_state(d, "a")["friction"], "the spec named a missing file")
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.phase_state(d, "a")["friction"], "the spec named a missing file")
        self.assertEqual([(e["outcome"], e.get("friction")) for e in self.land_events(d, "a")],
                         [("needs-review", None), ("landed", "the spec named a missing file")])
        wt = self.start("b")["worktree"]
        sha = self.commit_in(wt, "b.txt")
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        self.assertEqual(self.run_cli("land", "demo", "b", sha, "--friction", "slow")[0], quasar.EXIT_REVIEW)
        self.start("b")
        self.assertNotIn("friction", self.phase_state(d, "b"))

    # -- regressions found in the first live run

    def out(self, *args, cwd=None):
        return sh(*args, cwd=cwd or self.repo)

    def set_nebula(self, d, line):
        (d / "nebula.md").write_text(NEBULA_MD.replace("checks:\n", line + "\nchecks:\n", 1))

    def test_clean_keeps_what_pr_bodies_need(self):
        d = self.write_nebula([phase("a")])
        sha = self.pass_phase("a", "a.txt")
        wt = Path(self.phase_state(d, "a")["worktree"])
        self.assertTrue(wt.is_dir())
        self.assertEqual(self.run_cli("clean", "demo")[0], 0)
        self.assertFalse(wt.exists())
        self.assertEqual(self.out("git", "rev-parse", self.phase_state(d, 'a')['branch']), sha)
        code, out = self.run_cli("summary", "demo", "--phase", "a")
        self.assertEqual(code, 0, out)

    def test_clean_keeps_unfinished_work(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.run_cli("set", "demo", "a", "spec-defect")
        self.assertEqual(self.run_cli("clean", "demo")[0], 0)
        self.assertEqual(self.out("git", "rev-parse", self.phase_state(d, 'a')['branch']), sha)

    def test_pr_bodies_work_after_phase_branches_are_deleted(self):
        d = self.write_nebula([phase("a"), phase("b", ["a"])])
        self.pass_phase("a", "a.txt")
        sha = self.pass_phase("b", "b.txt")
        self.assertEqual(self.run_cli("clean", "demo", "--all")[0], 0)
        for pid in ("a", "b"):
            self.assertFalse(quasar.branch_exists(self.repo, self.phase_state(d, pid)["branch"]))
        code, out = self.run_cli("stack", "demo")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["entries"][1]["commit"], sha)
        code, out = self.run_cli("summary", "demo", "--phase", "b")
        self.assertEqual(code, 0, out)
        self.assertIn(f"Base: `{self.phase_state(d, 'a')['branch']}`", out)

    def rebased_phase(self, content="x = 1\n"):
        """Approve b, let a land first, then rebase b. Returns b's worktree."""
        self.write_nebula([phase("a"), phase("b")])
        self.start("a")
        wt = self.start("b")["worktree"]
        sha = self.commit_in(wt, "b.py", content)
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "b", sha, "pass")[0], 0)
        self.pass_phase("a", "a.txt")
        self.assertEqual(self.run_cli("land", "demo", "b", sha)[0], quasar.EXIT_BEHIND)
        sh("git", "rebase", "-q", "quasar/demo", cwd=wt)
        return wt

    def land_rebased(self, wt):
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        return self.run_cli("land", "demo", "b", self.out("git", "rev-parse", "HEAD", cwd=wt))

    def test_land_after_identical_rebase_needs_no_review(self):
        wt = self.rebased_phase()
        new = self.out("git", "rev-parse", "HEAD", cwd=wt)
        code, out = self.land_rebased(wt)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.branch_head("quasar/demo"), new)

    def test_land_after_rebase_next_to_another_phases_edit_needs_no_review(self):
        lines = [f"line {i}\n" for i in range(1, 8)]
        self.commit_in(self.repo, "f.txt", "".join(lines))
        self.write_nebula([phase("a"), phase("b")])
        a = self.start("a")["worktree"]
        wt = self.start("b")["worktree"]
        mine, theirs = list(lines), list(lines)
        mine[2], theirs[4] = "b's edit\n", "a's edit\n"  # one unchanged line between
        sha = self.commit_in(wt, "f.txt", "".join(mine))
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "b", sha, "pass")[0], 0)
        sha_a = self.commit_in(a, "f.txt", "".join(theirs))
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha_a, "pass")[0], 0)
        self.assertEqual(self.run_cli("land", "demo", "a", sha_a)[0], 0)
        sh("git", "rebase", "-q", "quasar/demo", cwd=wt)
        code, out = self.land_rebased(wt)
        self.assertEqual(code, 0, out)
        mine[4] = "a's edit\n"
        self.assertEqual(self.out("git", "show", "quasar/demo:f.txt"), "".join(mine).rstrip("\n"))

    def test_land_after_rebase_with_other_changes_exits_4(self):
        changes = {
            "new file": ("c.py", "y = 1\n"),
            "whitespace only": ("b.py", "if x:\n    y = 1\nz = 2\n"),
            "binary file": ("b.bin", "a\0b"),
        }
        for name, (filename, content) in changes.items():
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                wt = self.rebased_phase("if x:\n    y = 1\n    z = 2\n")
                new = self.commit_in(wt, filename, content)
                code, out = self.land_rebased(wt)
                self.assertEqual(code, quasar.EXIT_REVIEW, out)
                self.assertIn("differ from those approved", out)
                # a new review of the new commit lets it land
                self.assertEqual(self.run_cli("review", "demo", "b", new, "pass")[0], 0)
                self.assertEqual(self.run_cli("land", "demo", "b", new)[0], 0)

    def test_land_after_rebase_that_changes_binary_content_exits_4(self):
        wt = self.rebased_phase("a\0b")
        self.commit_in(wt, "b.py", "a\0c")
        code, out = self.land_rebased(wt)
        self.assertEqual(code, quasar.EXIT_REVIEW, out)

    def test_land_without_any_approval_exits_4(self):
        self.write_nebula([phase("b")])
        wt = self.start("b")["worktree"]
        self.commit_in(wt, "b.py")
        code, out = self.land_rebased(wt)
        self.assertEqual(code, quasar.EXIT_REVIEW, out)
        self.assertIn("has not been approved", out)

    def test_land_of_an_unchecked_sha_exits_1(self):
        self.write_nebula([phase("a")])
        wt = self.start("a")["worktree"]
        sha = self.commit_in(wt, "a.txt")
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 1, out)
        self.assertIn("checks and proof have not passed", out)
        self.assertEqual(self.branch_head("quasar/demo"), self.branch_head("main"))

    def test_land_of_a_sha_that_is_not_the_branch_head_exits_1(self):
        self.write_nebula([phase("a")])
        wt = self.start("a")["worktree"]
        first = self.commit_in(wt, "a.txt")
        self.commit_in(wt, "b.txt")
        code, out = self.run_cli("land", "demo", "a", first)
        self.assertEqual(code, 1, out)
        self.assertIn("not the head", out)

    def test_land_of_a_phase_that_is_not_running_exits_1(self):
        self.write_nebula([phase("a")])
        code, out = self.run_cli("land", "demo", "a", "HEAD")
        self.assertEqual(code, 1, out)
        self.assertIn("not running", out)

    def test_land_checks_its_conditions_in_order(self):
        # Behind, unchecked and unapproved all at once: being behind is reported first.
        self.write_nebula([phase("a"), phase("b")])
        wt = self.start("b")["worktree"]
        sha = self.commit_in(wt, "b.txt")
        self.pass_phase("a", "a.txt")
        self.assertEqual(self.run_cli("land", "demo", "b", sha)[0], quasar.EXIT_BEHIND)
        # Rebased but unchecked and unapproved: the missing check comes before the review.
        sh("git", "rebase", "-q", "quasar/demo", cwd=wt)
        new = self.out("git", "rev-parse", "HEAD", cwd=wt)
        self.assertEqual(self.run_cli("land", "demo", "b", new)[0], 1)
        self.assertEqual(self.run_cli("check", "demo", "b")[0], 0)
        self.assertEqual(self.run_cli("land", "demo", "b", new)[0], quasar.EXIT_REVIEW)

    def test_land_of_an_edited_spec_exits_1(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        spec = d / "phases" / "01-a.md"
        spec.write_text(spec.read_text().replace("- it works", "- it works better"))
        code, out = self.run_cli("land", "demo", "a", sha)
        self.assertEqual(code, 1, out)
        self.assertIn("changed after the phase started", out)

    def test_review_of_a_sha_not_on_the_phase_branch_exits_1(self):
        d = self.write_nebula([phase("a")])
        self.start("a")
        sh("git", "commit", "-q", "--allow-empty", "-m", "elsewhere", cwd=self.repo)
        for verdict in ("pass", "fail"):
            with self.subTest(verdict):
                code, out = self.run_cli("review", "demo", "a", "main", verdict)
                self.assertEqual(code, 1, out)
                self.assertIn(f"is not on {self.phase_state(d, 'a')['branch']}", out)

    def test_review_of_a_phase_that_is_not_running_exits_1(self):
        self.write_nebula([phase("a")])
        code, out = self.run_cli("review", "demo", "a", "HEAD", "fail")
        self.assertEqual(code, 1, out)
        self.assertIn("not running", out)

    def test_review_pass_can_be_recorded_twice(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "pass")[0], 0)
        self.assertEqual(self.phase_state(d, "a")["approved_sha"], sha)

    def fail_reviews(self, sha, n):
        return [self.run_cli("review", "demo", "a", sha, "fail")[0] for _ in range(n)]

    def test_fifth_failed_review_exits_5(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.assertEqual(self.fail_reviews(sha, 4), [0, 0, 0, 0])
        code, out = self.run_cli("review", "demo", "a", sha, "fail")
        self.assertEqual(code, quasar.EXIT_CAP, out)
        self.assertEqual(self.fail_reviews(sha, 1), [quasar.EXIT_CAP])     # and every one after
        ph = self.phase_state(d, "a")
        self.assertEqual(ph["fails_since_start"], 6)
        self.assertEqual(ph["counts"]["failed_reviews"], 6)

    def test_failed_review_needs_no_check(self):
        self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.assertEqual(self.fail_reviews(sha, 1), [0])

    def test_accepted_spec_change_restarts_the_cap_but_not_the_counts(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.assertEqual(self.fail_reviews(sha, 5)[-1], quasar.EXIT_CAP)
        # restarting without a spec change keeps the cap count
        self.start("a")
        self.assertEqual(self.fail_reviews(sha, 1), [quasar.EXIT_CAP])
        spec = d / "phases" / "01-a.md"
        spec.write_text(spec.read_text().replace("- it works", "- it works, clarified"))
        self.start("a")
        self.assertEqual(self.fail_reviews(sha, 4), [0, 0, 0, 0])
        self.assertEqual(self.fail_reviews(sha, 1), [quasar.EXIT_CAP])
        ph = self.phase_state(d, "a")
        self.assertEqual(ph["fails_since_start"], 5)
        self.assertEqual(ph["counts"]["failed_reviews"], 11)

    def test_fingerprint_changes_with_any_part_of_the_spec(self):
        d = self.write_nebula([phase("a"), phase("b")])
        neb = quasar.Nebula("demo")
        edits = [(d / "nebula.md", "- Start small.", "- Start small. Later decision."),
                 (d / "nebula.md", "Demonstrate", "Show"),
                 (d / "phases" / "02-b.md", "- it works", "- it works well")]
        for path, old, new in edits:
            with self.subTest(file=path.name, edit=new):
                before = neb.fingerprint()
                path.write_text(path.read_text().replace(old, new))
                self.assertNotEqual(neb.fingerprint(), before)
        before = neb.fingerprint()
        (d / "phases" / "02-b.md").rename(d / "phases" / "03-b.md")     # names count too
        self.assertNotEqual(neb.fingerprint(), before)
        self.assertEqual(neb.fingerprint(), neb.fingerprint())

    def test_approve_nebula_refuses_an_invalid_spec(self):
        self.write_nebula([phase("a", ["missing"])])
        neb = quasar.Nebula("demo")
        with self.assertRaises(quasar.QuasarError):
            quasar.approve_nebula(neb, neb.fingerprint())
        self.assertNotIn("approval", neb.load_state())

    def test_approval_status_is_none_current_or_changed(self):
        d = self.write_nebula([phase("a")])
        neb = quasar.Nebula("demo")
        self.assertEqual(quasar.approval_status(neb, neb.load_state()), "none")
        approval = quasar.approve_nebula(neb, neb.fingerprint())
        self.assertRegex(approval["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(approval, {"at": approval["at"], "fingerprint": neb.fingerprint()})
        self.assertEqual(neb.load_state()["approval"], approval)
        self.assertEqual(quasar.approval_status(neb, neb.load_state()), "current")
        (d / "nebula.md").write_text(NEBULA_MD + "- A later decision.\n")
        self.assertEqual(quasar.approval_status(neb, neb.load_state()), "changed")

    def test_status_shows_the_approval(self):
        d = self.write_nebula([phase("a")])
        neb = quasar.Nebula("demo")
        lines = self.run_cli("status", "demo")[1].splitlines()
        self.assertEqual(lines[1], "approval: none")
        self.assertNotIn("approval", json.loads(self.run_cli("status", "demo", "--json")[1]))
        approval = quasar.approve_nebula(neb, neb.fingerprint())
        lines = self.run_cli("status", "demo")[1].splitlines()
        self.assertEqual(lines[1], f"approval: current ({approval['at']})")
        self.assertEqual(json.loads(self.run_cli("status", "demo", "--json")[1])["approval"], approval)
        (d / "phases" / "01-a.md").write_text(phase("a", done="- it works, clarified"))
        lines = self.run_cli("status", "demo")[1].splitlines()
        self.assertEqual(lines[1], f"approval: changed since {approval['at']}")

    def write_report(self, text):
        path = Path(self.tmp.name) / "review.md"
        path.write_text(text)
        return str(path)

    def test_review_report_is_saved_with_its_verdict(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        saved = d / "reviews" / "a.md"
        code, out = self.run_cli("review", "demo", "a", sha, "fail",
                                 "--report", self.write_report("VERDICT: FAIL\nBlocking issues:\n- x\n"))
        self.assertEqual(code, 0, out)
        self.assertEqual(saved.read_text(), f"Verdict: fail at {sha}\n\nVERDICT: FAIL\nBlocking issues:\n- x\n")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        code, out = self.run_cli("review", "demo", "a", sha, "pass",
                                 "--report", self.write_report("VERDICT: PASS\n"))
        self.assertEqual(code, 0, out)
        self.assertEqual(saved.read_text(), f"Verdict: pass at {sha}\n\nVERDICT: PASS\n")   # replaced

    def test_review_report_is_saved_when_the_cap_is_reached(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.fail_reviews(sha, 4)
        code, out = self.run_cli("review", "demo", "a", sha, "fail", "--report", self.write_report("fifth\n"))
        self.assertEqual(code, quasar.EXIT_CAP, out)
        self.assertEqual((d / "reviews" / "a.md").read_text(), f"Verdict: fail at {sha}\n\nfifth\n")

    def test_review_report_is_not_saved_when_review_exits_1(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        saved = d / "reviews" / "a.md"
        # pass before check: refused, nothing saved
        code, out = self.run_cli("review", "demo", "a", sha, "pass", "--report", self.write_report("PASS\n"))
        self.assertEqual(code, 1, out)
        self.assertFalse(saved.exists())
        # an unreadable report records nothing, not even a failed review
        missing = str(Path(self.tmp.name) / "no-such-report.md")
        code, out = self.run_cli("review", "demo", "a", sha, "fail", "--report", missing)
        self.assertEqual(code, 1, out)
        self.assertIn("cannot read the review report", out)
        self.assertFalse(saved.exists())
        self.assertNotIn("counts", self.phase_state(d, "a"))
        # an earlier report stays when a later review is refused
        self.run_cli("review", "demo", "a", sha, "fail", "--report", self.write_report("first\n"))
        code, out = self.run_cli("review", "demo", "a", sha, "pass", "--report", self.write_report("PASS\n"))
        self.assertEqual(code, 1, out)
        self.assertEqual(saved.read_text(), f"Verdict: fail at {sha}\n\nfirst\n")

    def test_counts_record_checks_reviews_rebases_and_spec_defects(self):
        d = self.write_nebula([phase("a", checks=["test -f a.txt"]), phase("b")])
        info = self.start("a")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 1)          # ran and failed: counts
        sha = self.commit_in(info["worktree"], "a.txt")
        Path(info["worktree"], "README.md").write_text("dirty\n")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 1)          # refused: not counted
        sh("git", "checkout", "README.md", cwd=info["worktree"])
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)          # ran and passed: counts
        self.run_cli("review", "demo", "a", sha, "fail")
        self.run_cli("set", "demo", "a", "spec-defect")
        self.run_cli("set", "demo", "a", "spec-defect")                     # no change: not counted
        spec = d / "phases" / "01-a.md"
        spec.write_text(spec.read_text().replace("- it works", "- it works, clarified"))
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 1)          # refused: not counted
        self.start("a")
        self.assertEqual(self.phase_state(d, "a")["counts"],
                         {"checks": 2, "failed_reviews": 1, "rebases": 0, "spec_defects": 1})
        code, out = self.run_cli("status", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("\n      counts: checks 2, failed reviews 1, rebases 0, spec defects 1\n", out)
        self.assertEqual(out.count("counts:"), 1)                           # b has none
        status = json.loads(self.run_cli("status", "demo", "--json")[1])
        self.assertEqual(status["phases"]["a"]["counts"]["checks"], 2)
        self.assertNotIn("fails_since_start", status["phases"]["a"])         # spec change reset it

    def test_approve_and_merge_are_gone(self):
        for name in ("approve", "merge"):
            with self.subTest(name):
                with self.assertRaises(SystemExit):
                    with contextlib.redirect_stderr(io.StringIO()):
                        quasar.main([name, "demo", "a", "HEAD"])

    def test_slow_commands_time_out(self):
        slow = "echo started; sleep 30 & wait"
        cases = {"check": dict(checks=[slow]), "proof": dict(proof=[slow])}
        for name, kwargs in cases.items():
            with self.subTest(name):
                d = self.write_nebula([phase("a", **kwargs)])
                self.set_nebula(d, "timeout: 1")
                self.start("a")
                began = time.monotonic()
                code, out = self.run_cli("check", "demo", "a")
                self.assertLess(time.monotonic() - began, 15)
                self.assertEqual(code, 1, out)
                self.assertIn("timed out after 1s", out)
                self.assertIn("    started", out)

    def assert_processes_end(self, pids: Path) -> None:
        """Every process whose pid is listed in `pids` ends within 15s."""
        listed = [int(p) for p in pids.read_text().split()]
        self.assertEqual(len(listed), 2, listed)
        deadline = time.monotonic() + 15
        while (alive := [p for p in listed if is_running(p)]) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(alive, [], "processes the stopped command started are still running")

    def test_timeout_kills_everything_the_command_started(self):
        pids = Path(self.tmp.name).resolve() / "pids"
        d = self.write_nebula([phase("a", checks=[f"sleep 20 & echo $$ $! > '{pids}'; wait"])])
        self.set_nebula(d, "timeout: 1")
        self.start("a")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 1)
        self.assert_processes_end(pids)

    def test_timeout_is_validated(self):
        d = self.write_nebula([phase("a")])
        for value in ("0", "-5", "soon", "[1, 2]"):
            with self.subTest(value):
                self.set_nebula(d, f"timeout: {value}")
                code, out = self.run_cli("validate", "demo")
                self.assertEqual(code, 1, out)
                self.assertIn("'timeout' must be", out)

    def test_commands_get_no_input(self):
        self.write_nebula([phase("a", checks=["cat > /dev/null"], proof=["cat"])])
        self.start("a")
        proc = subprocess.Popen(shlex.split(self.cli_command("check", "demo", "a")),
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                start_new_session=True)
        try:
            self.assertEqual(proc.wait(timeout=15), 0)
        except subprocess.TimeoutExpired:
            self.fail("a command waited for input")
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.stdin.close()
            proc.wait()

    def test_commands_run_without_color(self):
        no_color = 'test -z "${FORCE_COLOR+x}${CLICOLOR_FORCE+x}" && test "$NO_COLOR" = 1 ' \
                   '&& test "$PYTHON_COLORS" = 0'
        d = self.write_nebula([phase("a", proof=["true"])])
        spec = d / "phases" / "01-a.md"
        spec.write_text(spec.read_text().replace('  - "true"', f"  - {no_color}")
                        .replace("checks:", f"checks:\n  - {no_color}", 1))
        self.start("a")
        with unittest.mock.patch.dict(os.environ, {"FORCE_COLOR": "1", "CLICOLOR_FORCE": "1",
                                                   "PYTHON_COLORS": "1"}):
            code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)

    def test_output_that_is_not_utf8_is_kept(self):
        self.write_nebula([phase("a", proof=["printf 'ok \\377\\n'"])])
        self.start("a")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)

    def test_stopping_check_stops_its_commands_and_cleans_up(self):
        base = Path(self.tmp.name).resolve()
        started, pids = base / "started", base / "pids"
        d = self.write_nebula([phase("a", checks=[
            f"sleep 20 & echo $$ $! > '{pids}'; touch '{started}'; wait"])])
        self.start("a")
        proc = subprocess.Popen(shlex.split(self.cli_command("check", "demo", "a")),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(started.exists())
        proc.terminate()
        self.assertNotEqual(proc.wait(timeout=15), 0)
        self.assertEqual(list((d / "checkouts").iterdir()), [])
        self.assert_processes_end(pids)

    def test_script_runs_directly_from_a_path_with_spaces(self):
        # Agents run the script as one quoted path, which works the same in bash and zsh.
        copy = Path(self.tmp.name) / "my plugin" / "quasar.py"
        copy.parent.mkdir()
        shutil.copy(ROOT / "scripts" / "quasar.py", copy)
        self.assertIn("usage:", self.out("bash", "-c", f'Q="{copy}"; "$Q" --help'))


SHA1 = "0123456789abcdef0123456789abcdef01234567"
SHA2 = "fedcba9876543210fedcba9876543210fedcba98"

LITERAL_ROUND = """\
Verdict: fail at 0123456789abcdef0123456789abcdef01234567

VERDICT: FAIL
Criteria:
- [PASS] it works: tests pass
- [FAIL] it is documented: README has no entry
  for the new flag. Catch: a test that every flag appears in README
Proof: FAIL: output shows only "ok"
Blocking issues:
- leftover debug print in x.py:3 Catch: lint rule banning print
Suggestions:
- none
"""

LITERAL_OUTPUT = """\
demo a round 1 at 0123456789
  [FAIL] it is documented: README has no entry for the new flag. Catch: a test that every flag appears in README
  proof: output shows only "ok"
  blocking: leftover debug print in x.py:3 Catch: lint rule banning print
1 phases reviewed, 2 rounds, 1 failed; first review passed for 0 of 1 phases
"""


class FindingsFixture(Fixture):
    def write_round(self, phase_id, n, text, name="demo"):
        code, out = self.run_cli("dir", name)
        self.assertEqual(code, 0, out)
        path = Path(out.strip()) / "reviews" / phase_id / f"{n:03d}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def passing(self, sha=SHA2):
        return f"Verdict: pass at {sha}\n\nVERDICT: PASS\nCriteria:\n- [PASS] it works: yes\n" \
               "Proof: PASS: shows it\nBlocking issues:\n- none\nSuggestions:\n- none\n"

    def findings_json(self, *names):
        code, out = self.run_cli("findings", *names, "--json")
        self.assertEqual(code, 0, out)
        return json.loads(out)


class FindingsLiteralTests(FindingsFixture):
    def test_literal_example_text_and_json(self):
        self.write_round("a", 1, LITERAL_ROUND)
        self.write_round("a", 2, self.passing())
        code, out = self.run_cli("findings", "demo")
        print("\n$ quasar.py findings demo\n" + out, end="")
        self.assertEqual(code, 0, out)
        self.assertEqual(out, LITERAL_OUTPUT)
        data = self.findings_json("demo")
        self.assertEqual(data["rounds"][0], {
            "nebula": "demo", "phase": "a", "round": 1, "sha": SHA1, "verdict": "fail",
            "failed_criteria": ["[FAIL] it is documented: README has no entry for the new flag. "
                                "Catch: a test that every flag appears in README"],
            "proof_failure": "output shows only \"ok\"",
            "blocking": ["leftover debug print in x.py:3 Catch: lint rule banning print"]})


class FindingsTests(FindingsFixture):
    def write_report(self, text):
        path = Path(self.tmp.name) / "review.md"
        path.write_text(text)
        return str(path)

    def test_numbered_criteria_keep_their_label(self):
        report = textwrap.dedent("""\
            VERDICT: FAIL
            Criteria:
            - [PASS] D1 The flag is parsed: cli.py:12
            - [FAIL] D2 The flag is documented: README has no entry for it.
              Catch: a test that every flag appears in README
            - [PASS] D3 The proof runs the flag: shows it
            - [FAIL] D4 The stop rule holds: loop.py:30 sleeps 1s, not 30 minutes. Catch: judgment
            Proof: PASS: shows the flag
            Blocking issues:
            - none
            Suggestions:
            - none
            """)
        expected = ["[FAIL] D2 The flag is documented: README has no entry for it. "
                    "Catch: a test that every flag appears in README",
                    "[FAIL] D4 The stop rule holds: loop.py:30 sleeps 1s, not 30 minutes. Catch: judgment"]
        found = quasar.review_findings(report)
        print(f"\nreview_findings: {json.dumps(found['failed_criteria'])}", end="")
        self.assertEqual(found["failed_criteria"], expected)
        self.write_round("a", 1, f"Verdict: fail at {SHA1}\n\n{report}")
        recorded = self.findings_json("demo")["rounds"][0]["failed_criteria"]
        print(f"\nfindings --json: {json.dumps(recorded)}", end="")
        self.assertEqual(recorded, expected)

    def test_failed_done_when_reads_numbered_fail_lines_only(self):
        report = textwrap.dedent("""\
            **Criteria:**
            - **[FAIL] D12** sorted after D3: x.py:1
            - [FAIL] D3 first: y.py:2
            - [fail]  d3 again in lower case
            - [PASS] D1 fine
            - [FAIL] The item with no number
            - [FAIL] D7x is not a number label
            Blocking issues:
            - [FAIL] D9 outside Criteria
            """)
        self.assertEqual(quasar.failed_done_when(report), [3, 12])
        self.assertEqual(quasar.failed_done_when("VERDICT: FAIL\nno structure at all\n"), [])

    def test_every_review_round_is_kept_beside_the_latest_report(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        code, out = self.run_cli("review", "demo", "a", sha, "fail", "--report", self.write_report("first\n"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        code, out = self.run_cli("review", "demo", "a", sha, "pass", "--report", self.write_report("second\n"))
        self.assertEqual(code, 0, out)
        self.assertEqual((d / "reviews" / "a.md").read_text(), f"Verdict: pass at {sha}\n\nsecond\n")
        self.assertEqual((d / "reviews" / "a" / "001.md").read_text(), f"Verdict: fail at {sha}\n\nfirst\n")
        self.assertEqual((d / "reviews" / "a" / "002.md").read_text(), f"Verdict: pass at {sha}\n\nsecond\n")
        self.assertEqual(sorted(p.name for p in (d / "reviews" / "a").iterdir()), ["001.md", "002.md"])

    def test_rounds_number_on_from_the_highest_and_survive_a_new_spec(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        rounds = d / "reviews" / "a"
        rounds.mkdir(parents=True)
        (rounds / "007.md").write_text("old\n")
        (rounds / "notes.md").write_text("not a round\n")
        self.run_cli("review", "demo", "a", sha, "fail", "--report", self.write_report("eighth\n"))
        self.assertEqual((rounds / "008.md").read_text(), f"Verdict: fail at {sha}\n\neighth\n")
        # a changed spec, accepted by start, keeps the rounds
        (d / "phases" / "01-a.md").write_text(phase("a", done="- it works well"))
        code, out = self.run_cli("start", "demo", "a")
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(p.name for p in rounds.iterdir()), ["007.md", "008.md", "notes.md"])

    def test_review_without_a_report_writes_no_round(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "fail")[0], 0)
        self.assertFalse((d / "reviews").exists())
        self.assertEqual(self.run_cli("findings", "demo"),
                         (0, "0 phases reviewed, 0 rounds, 0 failed; first review passed for 0 of 0 phases\n"))

    def test_text_leaves_out_pass_rounds_and_none_items_but_counts_them(self):
        self.write_round("b", 1, self.passing())
        self.write_round("a", 1, textwrap.dedent(f"""\
            Verdict: fail at {SHA1}

            VERDICT: FAIL
            Criteria:
            - [FAIL] first: wrong
              and still
              wrong
            Proof: PASS: fine
            Blocking issues:
            - None.
            - none (the criteria cover it)
            - a real one
              continued
            Suggestions:
            - [FAIL] not a criterion
            - suggestion, not blocking
            """))
        self.write_round("a", 2, f"Verdict: fail at {SHA2}\n\nVERDICT: FAIL\nBlocking issues:\n- none\n")
        self.write_round("a", 3, self.passing())
        code, out = self.run_cli("findings", "demo")
        self.assertEqual(code, 0, out)
        self.assertEqual(out, textwrap.dedent("""\
            demo a round 1 at 0123456789
              [FAIL] first: wrong and still wrong
              blocking: a real one continued
            demo a round 2 at fedcba9876
            2 phases reviewed, 4 rounds, 2 failed; first review passed for 1 of 2 phases
            """))

    def test_no_names_covers_every_nebula_and_a_name_covers_only_that_one(self):
        self.write_round("a", 1, LITERAL_ROUND, name="beta")
        self.write_round("x", 1, f"Verdict: fail at {SHA2}\n\nBlocking issues:\n- alpha issue\n", name="alpha")
        self.run_cli("dir", "gamma")   # no reviews folder: no rounds, not an error
        code, out = self.run_cli("findings")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines()[0], "alpha x round 1 at fedcba9876")
        self.assertIn("beta a round 1 at 0123456789", out)
        self.assertTrue(out.endswith("2 phases reviewed, 2 rounds, 2 failed; first review passed for 0 of 2 phases\n"))
        code, out = self.run_cli("findings", "beta")
        self.assertEqual(code, 0, out)
        self.assertNotIn("alpha", out)
        self.assertIn("1 phases reviewed, 1 rounds, 1 failed", out)
        self.assertEqual(self.run_cli("findings", "gamma")[0], 0)
        self.assertEqual([r["nebula"] for r in self.findings_json("gamma", "alpha")["rounds"]], ["alpha"])

    def test_an_unknown_name_exits_1(self):
        self.write_round("a", 1, LITERAL_ROUND)
        code, out = self.run_cli("findings", "demo", "nope")
        self.assertEqual(code, 1)
        self.assertIn("error: no nebula named nope", out)

    def test_outside_a_git_repository_it_fails_like_list(self):
        outside = Path(self.tmp.name) / "plain"
        outside.mkdir()
        os.chdir(outside)
        code, out = self.run_cli("findings")
        self.assertEqual((code, out), self.run_cli("list"))
        self.assertEqual(code, 1)

    def test_json_lists_every_round_with_the_schema(self):
        self.write_round("a", 1, LITERAL_ROUND)
        self.write_round("a", 2, self.passing())
        self.write_round("b", 1, self.passing(SHA1))
        data = self.findings_json()
        self.assertEqual(set(data), {"rounds", "phases_reviewed", "rounds_total", "rounds_failed",
                                     "first_review_passed"})
        self.assertEqual((data["phases_reviewed"], data["rounds_total"], data["rounds_failed"],
                          data["first_review_passed"]), (2, 3, 1, 1))
        self.assertEqual([(r["phase"], r["round"], r["verdict"]) for r in data["rounds"]],
                         [("a", 1, "fail"), ("a", 2, "pass"), ("b", 1, "pass")])
        self.assertEqual(data["rounds"][1], {"nebula": "demo", "phase": "a", "round": 2, "sha": SHA2,
                                             "verdict": "pass", "failed_criteria": [],
                                             "proof_failure": None, "blocking": []})

    def test_a_report_with_no_structure_still_counts(self):
        self.write_round("a", 1, f"Verdict: fail at {SHA1}\n\nI did not like it.\n- [FAIL] stray\n\x00\n")
        self.write_round("b", 1, f"Verdict: pass at {SHA2}\n\n")
        self.write_round("c", 1, "")
        code, out = self.run_cli("findings", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("demo a round 1 at 0123456789\n", out)
        self.assertNotIn("stray", out)
        self.assertTrue(out.endswith("3 phases reviewed, 3 rounds, 2 failed; first review passed for 1 of 3 phases\n"))
        a = self.findings_json()["rounds"][0]
        self.assertEqual((a["verdict"], a["failed_criteria"], a["proof_failure"], a["blocking"]),
                         ("fail", [], None, []))

    def test_tolerant_parsing_of_bold_preamble_and_stray_lines(self):
        self.write_round("a", 1, textwrap.dedent(f"""\
            Verdict: fail at {SHA1}

            Here is my review.

            **VERDICT: FAIL**

            **Criteria:**

            - [FAIL] one: bad
            A stray line, not indented: ignored.
              and this is not joined, the item above was closed
            - [PASS] two: good
            - [fail] three: lower case

            **proof:** FAIL - a dash separator
              continued on the next line
            **BLOCKING ISSUES:**
            - first issue
            Not an item.
            -
            - NONE
            SUGGESTIONS:
            - not blocking
            """))
        r = self.findings_json()["rounds"][0]
        self.assertEqual(r["failed_criteria"], ["[FAIL] one: bad", "[fail] three: lower case"])
        self.assertEqual(r["proof_failure"], "a dash separator continued on the next line")
        self.assertEqual(r["blocking"], ["first issue"])

    def test_proof_line_separators(self):
        cases = {"Proof: FAIL: colon": "colon", "Proof: FAIL space": "space", "PROOF: fail-dash": "dash",
                 "**Proof: FAIL:** bold": "bold", "Proof: FAILED: no separator": None,
                 "Proof: PASS: fine": None, "Proof: FAILURE": None}
        for n, (line, expected) in enumerate(cases.items(), 1):
            self.write_round("a", n, f"Verdict: fail at {SHA1}\n\nVERDICT: FAIL\n{line}\n")
        got = [r["proof_failure"] for r in self.findings_json()["rounds"]]
        self.assertEqual(got, list(cases.values()))

    def test_only_three_digit_round_files_are_read(self):
        rounds = self.write_round("a", 1, f"Verdict: fail at {SHA1}\n\nBlocking issues:\n- in 001.md\n").parent
        for name in ("01.md", "0001.md", "002.txt", "abc.md", "003.md.bak", "1x3.md"):
            (rounds / name).write_text(f"Verdict: fail at {SHA1}\n\nBlocking issues:\n- in {name}\n")
        (rounds / "004.md").mkdir()
        data = self.findings_json()
        self.assertEqual([r["blocking"] for r in data["rounds"]], [["in 001.md"]])

    def test_findings_changes_nothing(self):
        path = self.write_round("a", 1, LITERAL_ROUND)
        before = sorted(str(p) for p in self.home.rglob("*"))
        self.run_cli("findings")
        self.run_cli("findings", "demo", "--json")
        self.assertEqual(sorted(str(p) for p in self.home.rglob("*")), before)
        self.assertEqual(path.read_text(), LITERAL_ROUND)

    def test_help_describes_the_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            quasar.main(["findings", "--help"])
        text = " ".join(out.getvalue().split())
        self.assertIn("failed review findings", text)
        self.assertIn("first-review pass rate", text)
        self.assertIn("first-review pass rate", " ".join(quasar.build_parser().format_help().split()))


class RenderTests(Fixture):
    def test_render_is_one_document_with_every_phase(self):
        self.write_nebula([phase("a", checks=("true",)), phase("b", deps=("a",))])
        code, out = self.run_cli("render", "demo")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("# Demo nebula\n"))
        self.assertIn("`demo` · 2 phases (2 pending)", out)
        self.assertIn("| 2 | Phase b (`b`) | `a` | Pending |", out)
        self.assertIn("## Goal\nDemonstrate the scheduler.", out)
        self.assertIn("## Phase 1: Phase a", out)
        self.assertIn("### Done when\n- it works", out)
        self.assertIn("**Checks, run after every phase**\n\n```bash\ntest -f README.md\n```", out)
        self.assertIn("**Proof**\n\n```bash\nls\n```", out)
        self.assertNotIn("mermaid", out)               # the phase table shows dependencies
        self.assertNotIn("\n---\nid:", out)          # no raw frontmatter

    def test_render_leaves_headings_inside_code_alone(self):
        text = phase("a", done="- it works\n\n```\n## not a heading\n```\n\n### Detail")
        self.write_nebula([text])
        code, out = self.run_cli("render", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("```\n## not a heading\n```", out)
        self.assertIn("#### Detail", out)

    def test_render_shows_status_and_spec_problems(self):
        d = self.write_nebula([phase("a"), phase("b", deps=("missing",))])
        code, out = self.run_cli("render", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("> - error: 02-b.md: depends_on unknown phase 'missing'", out)
        (d / "phases" / "02-b.md").write_text(phase("b", deps=("a",)))
        self.assertEqual(self.run_cli("start", "demo", "a")[0], 0)
        code, out = self.run_cli("render", "demo")
        self.assertIn("| 1 | Phase a (`a`) | none | Running |", out)
        self.assertNotIn("The spec has errors", out)

    def test_render_out_writes_the_file(self):
        self.write_nebula([phase("a")])
        target = Path(self.tmp.name) / "view" / "demo.md"
        code, out = self.run_cli("render", "demo", "--out", str(target))
        self.assertEqual(code, 0, out)
        self.assertEqual(Path(out.strip()), target.resolve())
        self.assertTrue(target.read_text().startswith("# Demo nebula"))

    def test_render_unknown_nebula_fails_without_creating_it(self):
        code, out = self.run_cli("render", "nope")
        self.assertEqual(code, 1)
        self.assertIn("missing", out)
        self.assertFalse((self.home / quasar.repo_key(self.repo) / "nope").exists())


class MarkdownTests(unittest.TestCase):
    def html(self, text):
        return view.md_to_html(textwrap.dedent(text))

    def test_blocks(self):
        out = self.html("""\
            # Title
            Some *text* with `a < b` and **bold**
            wrapped.

            - one
              continued
              - nested `x`
            - two

            1. first
            2. second
               1. inner

            > quoted

            | A | B |
            | --- | --- |
            | `x \\| y` | 2 |

            ```bash
            ## not a heading <b>
            ```
            ---
            """)
        self.assertIn("<h1>Title</h1>", out)
        self.assertIn("<p>Some <em>text</em> with <code>a &lt; b</code> and <strong>bold</strong>\nwrapped.</p>", out)
        self.assertIn("<li>one\ncontinued\n<ul>\n<li>nested <code>x</code></li>\n</ul></li>\n<li>two</li>", out)
        self.assertIn("<ol>\n<li>first</li>\n<li>second\n<ol>\n<li>inner</li>\n</ol></li>\n</ol>", out)
        self.assertIn("<blockquote>\n<p>quoted</p>\n</blockquote>", out)
        self.assertIn("<th>A</th>", out)
        self.assertIn("<td><code>x | y</code></td>", out)
        self.assertIn('<pre data-lang="bash"><code>## not a heading &lt;b&gt;</code></pre>', out)
        self.assertTrue(out.endswith("<hr>"))

    def test_html_and_unsafe_links_are_not_live(self):
        out = self.html("""\
            <script>alert(1)</script> [x](javascript:alert(1)) [ok](https://example.com/a?b=1&c=2)
            [mail](mailto:a@example.com) [here](#goal)
            see https://example.com/page. snake_case_name and 2 * 3 * 4 stay plain
            """)
        self.assertNotIn("<script>", out)
        self.assertNotIn('href="javascript', out)
        self.assertIn('<a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener">ok</a>', out)
        self.assertIn('<a href="mailto:a@example.com" target="_blank" rel="noopener">mail</a>', out)
        self.assertIn('<a href="#goal" target="_blank" rel="noopener">here</a>', out)
        self.assertIn("snake_case_name and 2 * 3 * 4 stay plain", out)


class ServerFixture(Fixture):
    """Serves the review page for `self.neb` from a thread."""

    def serve(self):
        server = view.make_server(self.neb, *quasar.viewer_hooks(self.neb, view))
        # shutdown() waits for the loop's next poll: 0.5s at the default interval
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                  daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        return f"http://127.0.0.1:{server.server_port}"

    def call(self, url, body=None, headers=None, origin=True):
        """GET, or POST `body` as JSON with the page's own Origin, as its browser would;
        origin=False sends none, as a script would."""
        data = None if body is None else json.dumps(body).encode()
        own = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
        request = urllib.request.Request(url, data=data, headers={
            **({"Content-Type": "application/json"} if data else {}),
            **({"Origin": own} if data and origin else {}), **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode()

    def approve(self, base, **kwargs):
        """Approve as the page does: with the fingerprint of the spec it last loaded."""
        fingerprint = json.loads(self.call(base + "/api/doc")[1])["fingerprint"]
        return self.call(base + "/api/approve", {"fingerprint": fingerprint}, **kwargs)


class ViewTests(ServerFixture):
    def setUp(self):
        super().setUp()
        self.write_nebula([phase("a"), phase("b", deps=("a",))])
        self.neb = quasar.Nebula("demo")

    def test_page_and_document(self):
        base = self.serve()
        code, page = self.call(base + "/")
        self.assertEqual(code, 200)
        self.assertIn("<title>demo</title>", page)
        self.assertIn("@media (prefers-color-scheme: dark)", page)
        code, body = self.call(base + "/api/doc")
        doc = json.loads(body)
        self.assertEqual((doc["name"], doc["title"]), ("demo", "Demo nebula"))
        self.assertEqual(doc["approval"], {"status": "none", "at": None})
        by_id = {s["id"]: s for s in doc["sections"]}
        self.assertEqual([s["id"] for s in doc["sections"]][:6],
                         ["overview", "needs-you", "goal", "delivers", "decided", "commands"])
        self.assertIn("<h1>Demo nebula</h1>", by_id["overview"]["html"])
        self.assertNotIn("chips", by_id["overview"]["html"])     # the page's graph lists the phases
        self.assertEqual(doc["phases"][1]["deps"], ["a"])
        self.assertIn("<p>Demonstrate the scheduler.</p>", by_id["goal"]["html"])
        self.assertEqual(by_id["phase-b"]["path"], "Phase 2: Phase b")
        self.assertEqual({k: by_id["phase-b-done-when"][k] for k in ("kind", "parent", "path")},
                         {"kind": "human", "parent": "phase-b", "path": "Phase 2: Phase b › Done when"})
        self.assertEqual({k: by_id["phase-b-context"][k] for k in ("kind", "label")},
                         {"kind": "agent", "label": "context"})
        self.assertEqual(by_id["phase-b-proof-commands"]["label"], "1 proof command")
        self.assertEqual((by_id["commands"]["kind"], by_id["commands"]["label"]), ("agent", "1 check"))
        # the page picks up spec edits, and only the edited section's hash changes
        before = json.loads(self.call(base + "/api/state")[1])["hash"]
        self.assertEqual(before, doc["hash"])
        path = self.neb.dir / "nebula.md"
        path.write_text(path.read_text().replace("Demonstrate", "Show"))
        after = json.loads(self.call(base + "/api/doc")[1])
        self.assertNotEqual(json.loads(self.call(base + "/api/state")[1])["hash"], before)
        changed = [s["id"] for s, t in zip(doc["sections"], after["sections"]) if s["hash"] != t["hash"]]
        self.assertEqual(changed, ["goal"])
        # comments, approval, status, reviews and proofs all change the hash
        hashes = [after["hash"]]
        for change in (lambda: view.add_comment(self.neb, "why?", "Show", "Goal"),
                       lambda: quasar.approve_nebula(self.neb, self.neb.fingerprint()),
                       lambda: self.run_cli("set", "demo", "b", "spec-defect", "--note", "unclear"),
                       lambda: (self.neb.reviews_dir.mkdir(), (self.neb.reviews_dir / "a.md").write_text(
                           "Verdict: fail at " + "0" * 40 + "\n\nVERDICT: FAIL\n")),
                       lambda: (self.neb.proofs_dir.mkdir(), (self.neb.proofs_dir / "a.md").write_text(
                           "# Proof: Phase a\n\nCommit: `" + "0" * 40 + "`\n"))):
            change()
            hashes.append(json.loads(self.call(base + "/api/state")[1])["hash"])
        self.assertEqual(len(set(hashes)), len(hashes))

    def needs_you(self, base):
        return json.loads(self.call(base + "/api/doc")[1])["needs_you"]

    def test_needs_you_lists_a_reason_for_each_thing_that_needs_the_person(self):
        base = self.serve()
        self.assertEqual(len(self.needs_you(base)), 1)                  # approval due
        self.assertEqual(self.approve(base)[0], 200)
        self.assertEqual(self.needs_you(base), [])                      # nothing
        view.add_comment(self.neb, "Why?", "Demonstrate", "Goal", section_id="goal")
        self.assertEqual(len(self.needs_you(base)), 1)                  # an open comment
        view.set_resolved(self.neb, "c1", True)
        self.assertEqual(self.run_cli("set", "demo", "b", "spec-defect", "--note", "unclear")[0], 0)
        reasons = self.needs_you(base)                                  # a spec defect
        self.assertEqual(len(reasons), 1)
        self.assertTrue(all(isinstance(r, str) and r for r in reasons), reasons)

    def test_needs_you_leaves_every_section_hash_unchanged(self):
        view.add_comment(self.neb, "Why?", "Demonstrate", "Goal", section_id="goal")
        data = quasar.nebula_page(self.neb, view.load_comments(self.neb))
        self.assertTrue(data["needs_you"])
        without = {k: v for k, v in data.items() if k != "needs_you"}
        hashes = [[s["hash"] for s in view.build_doc(lambda n, d=d: d, [])["sections"]] for d in (data, without)]
        self.assertEqual(hashes[0], hashes[1])
        self.assertEqual(view.build_doc(lambda n: without, [])["needs_you"], [])

    def test_request_is_its_own_agent_section(self):
        path = self.neb.dir / "nebula.md"
        path.write_text(path.read_text().replace("## Goal", "## Request\n> (2026-01-02, the user) make it "
                                                 "demonstrate things\n\n## Background\nSome history.\n\n## Goal"))
        doc = json.loads(self.call(self.serve() + "/api/doc")[1])
        ids = [s["id"] for s in doc["sections"]]
        self.assertEqual(ids[:7], ["overview", "needs-you", "goal", "delivers", "decided", "request", "background"])
        request = doc["sections"][5]
        self.assertEqual({k: request[k] for k in ("kind", "parent", "path", "label")},
                         {"kind": "agent", "parent": None, "path": "Request", "label": "request"})
        self.assertIn("make it demonstrate things", request["html"])
        self.assertNotIn("make it demonstrate", doc["sections"][0]["html"])

    def test_approve_route(self):
        base = self.serve()
        code, body = self.approve(base)
        self.assertEqual(code, 200, body)
        self.assertEqual(quasar.Nebula("demo").load_state()["approval"], json.loads(body))
        doc = json.loads(self.call(base + "/api/doc")[1])
        self.assertEqual(doc["approval"], {"status": "current", "at": json.loads(body)["at"]})
        self.assertIn("Nothing needs you right now.", doc["sections"][1]["html"])
        (self.neb.dir / "phases" / "02-b.md").write_text(phase("b", deps=("a",), done="- more"))
        doc = json.loads(self.call(base + "/api/doc")[1])
        self.assertEqual(doc["approval"]["status"], "changed")
        self.assertIn("The spec changed since you approved it", doc["sections"][1]["html"])
        # another site can't approve, and an invalid spec can't be approved
        self.assertEqual(self.approve(base, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.approve(base, headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.neb.load_state()["approval"]["at"], json.loads(body)["at"])
        (self.neb.dir / "phases" / "02-b.md").write_text(phase("b", deps=("missing",)))
        code, body = self.approve(base)
        self.assertEqual(code, 400)
        self.assertIn("depends_on unknown phase 'missing'", json.loads(body)["error"])
        doc = json.loads(self.call(base + "/api/doc")[1])
        self.assertIn("found errors", doc["sections"][1]["html"])

    def test_comment_round_trip_between_page_and_cli(self):
        base = self.serve()
        code, body = self.call(base + "/api/comments", {
            "body": "Is this enough?", "quote": "it works", "section": "Phase 1: Phase a › Done when"})
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["id"], "c1")
        code, out = self.run_cli("comments", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("c1  open  Phase 1: Phase a › Done when", out)
        self.assertIn("    > it works", out)
        self.assertIn("): Is this enough?", out)
        self.assertEqual(self.run_cli("comments", "demo", "--reply", "c1", "Added a criterion.",
                                      "--resolve", "c1")[0], 0)
        state = json.loads(self.call(base + "/api/state")[1])
        self.assertTrue(state["comments"][0]["resolved"])
        self.assertEqual([e["author"] for e in state["comments"][0]["thread"]], ["you", "agent"])
        self.assertEqual(self.run_cli("comments", "demo"), (0, "no open comments\n"))
        self.assertIn("c1  resolved", self.run_cli("comments", "demo", "--all")[1])
        self.assertEqual(self.call(base + "/api/comments/c1/resolve", {"resolved": False})[0], 200)
        self.assertEqual(self.call(base + "/api/comments/c1/reply", {"body": "One more thing"})[0], 200)
        self.assertEqual(len(json.loads(self.run_cli("comments", "demo", "--json")[1])[0]["thread"]), 3)
        self.assertEqual(self.call(base + "/api/comments", {"body": "again", "quote": "b"})[0], 200)
        self.assertEqual([c["id"] for c in view.load_comments(self.neb)], ["c1", "c2"])

    def test_bad_requests(self):
        base = self.serve()
        self.assertEqual(self.call(base + "/api/comments", {"body": "  "})[0], 400)
        self.assertEqual(self.call(base + "/api/comments/c9/reply", {"body": "x"})[0], 400)
        self.assertEqual(self.call(base + "/api/nope")[0], 404)
        code, out = self.run_cli("comments", "demo", "--resolve", "c9")
        self.assertEqual(code, 1)
        self.assertIn("no comment 'c9'", out)

    def test_other_sites_are_refused(self):
        base = self.serve()
        self.assertEqual(self.call(base + "/api/doc", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.call(base + "/api/comments", {"body": "x"},
                                   headers={"Origin": "https://evil.example"})[0], 403)
        request = urllib.request.Request(base + "/api/comments", data=b'{"body": "x"}',
                                         headers={"Content-Type": "text/plain", "Origin": base})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 400)
        caught.exception.close()
        self.assertEqual(view.load_comments(self.neb), [])

    def assert_not_approved(self):
        self.assertNotIn("approval", self.neb.load_state())
        self.assertNotIn("approved", [e["kind"] for e in view.load_events(self.neb)])

    def test_audit_page_safety_every_post_needs_the_pages_own_origin(self):
        base = self.serve()
        view.add_comment(self.neb, "Why?", "Show", "Goal")
        fingerprint = json.loads(self.call(base + "/api/doc")[1])["fingerprint"]
        posts = {"/api/approve": {"fingerprint": fingerprint}, "/api/send": {},
                 "/api/comments": {"body": "x"}, "/api/comments/c1/reply": {"body": "x"},
                 "/api/comments/c1/resolve": {"resolved": True},
                 "/api/seen": {"seen": {"goal": {"h": "0", "t": "x"}}}}
        for path, body in posts.items():
            for how in ({"origin": False}, {"headers": {"Origin": "https://evil.example"}},
                        {"headers": {"Origin": "null"}}):
                with self.subTest(path=path, **how):
                    code, out = self.call(base + path, body, **how)
                    self.assertEqual(code, 403, out)
                    self.assertIn("only answers its own address", json.loads(out)["error"])
        # nothing was changed by the refused requests
        self.assert_not_approved()
        self.assertEqual(view.load_events(self.neb), [])
        comments = view.load_comments(self.neb)
        self.assertEqual([(c["id"], len(c["thread"]), c["resolved"]) for c in comments], [("c1", 1, False)])
        self.assertFalse((self.neb.dir / "seen.json").exists())
        # GETs need no Origin, as before
        for path in ("/", "/api/ping", "/api/doc", "/api/state", "/api/seen"):
            self.assertEqual(self.call(base + path)[0], 200, path)
        # the page's own Origin, on either of its names, with the current fingerprint, approves
        local = base.replace("127.0.0.1", "localhost")
        code, out = self.call(base + "/api/approve", {"fingerprint": fingerprint},
                              headers={"Origin": local, "Host": local.split("//")[1]})
        self.assertEqual(code, 200, out)
        self.assertEqual(self.neb.load_state()["approval"]["fingerprint"], fingerprint)
        self.assertEqual([e["kind"] for e in view.load_events(self.neb)], ["approved"])

    def test_audit_page_safety_approve_covers_only_the_spec_the_page_showed(self):
        base = self.serve()
        shown = json.loads(self.call(base + "/api/doc")[1])["fingerprint"]
        self.assertEqual(shown, self.neb.fingerprint())
        path = self.neb.dir / "phases" / "02-b.md"
        path.write_text(path.read_text().replace("it works", "it works, and also deletes the data"))
        code, out = self.call(base + "/api/approve", {"fingerprint": shown})
        self.assertEqual(code, 409, out)
        self.assertIn("the spec changed since the page loaded", json.loads(out)["error"])
        self.assert_not_approved()
        for body in ({}, {"fingerprint": None}, {"fingerprint": 123}, {"fingerprint": ["x"]}):
            with self.subTest(body=body):
                code, out = self.call(base + "/api/approve", body)
                self.assertEqual(code, 400, out)
                self.assertIn("fingerprint", json.loads(out)["error"])
                self.assert_not_approved()
        # the page reloads, shows the edit, and approving that works
        shown = json.loads(self.call(base + "/api/doc")[1])["fingerprint"]
        code, out = self.call(base + "/api/approve", {"fingerprint": shown})
        self.assertEqual(code, 200, out)
        self.assertEqual(json.loads(out)["fingerprint"], shown)
        self.assertEqual([e["kind"] for e in view.load_events(self.neb)], ["approved"])
        self.assertEqual(json.loads(self.call(base + "/api/doc")[1])["approval"]["status"], "current")

    def test_audit_page_safety_own_actions_leave_every_section_unchanged(self):
        base = self.serve()
        before = {s["id"]: s["hash"] for s in json.loads(self.call(base + "/api/doc")[1])["sections"]}
        self.assertEqual(self.approve(base)[0], 200)
        self.assertEqual(self.call(base + "/api/comments", {"body": "Why?", "quote": "Demonstrate",
                                                           "section": "Goal"})[0], 200)
        self.assertEqual(self.call(base + "/api/comments/c1/reply", {"body": "Also"})[0], 200)
        self.assertEqual(self.call(base + "/api/send", {})[0], 200)
        doc = json.loads(self.call(base + "/api/doc")[1])
        self.assertIn("1 open comment", doc["sections"][1]["html"])    # Needs you did change...
        self.assertEqual({s["id"]: s["hash"] for s in doc["sections"]}, before)   # ...but not as an edit

    def test_server_starts_without_a_dns_lookup(self):
        # HTTPServer looks up its own name on bind; with slow DNS that stalls 35s
        # (GitHub's macOS runners, a laptop offline or on a VPN).
        with unittest.mock.patch("socket.getfqdn", side_effect=AssertionError("DNS lookup")):
            server = view.make_server(self.neb, lambda n: "<html></html>", lambda seen: {}, 0)
        server.server_close()
        self.assertEqual(server.server_name, "127.0.0.1")

    def test_view_starts_reuses_and_stops_a_background_server(self):
        code, out = self.run_cli("view", "demo", "--no-open")
        self.assertEqual(code, 0, out)
        self.addCleanup(lambda: self.run_cli("view", "demo", "--stop"))
        url = out.strip()
        self.assertEqual(self.call(url + "api/ping")[0], 200)
        self.assertEqual(self.run_cli("view", "demo", "--no-open"), (0, url + "\n"))
        self.assertEqual(self.run_cli("view", "demo", "--stop"), (0, "ok: viewer stopped\n"))
        for _ in range(50):
            if not (self.neb.dir / "view.json").exists():
                break
            time.sleep(0.1)
        self.assertFalse((self.neb.dir / "view.json").exists())
        self.assertIsNone(view.running(self.neb))


REVIEW = """\
VERDICT: PASS
Criteria:
- [PASS] Status shows the approval: status prints 'approval: current'
  on its second line.
- [FAIL] Report saved on exit 1: nothing is saved, as asked.
Proof: PASS: the output shows the report file and its verdict line.
Blocking issues:
- none
Suggestions:
- Mention the report in the README.
"""

PROOF = """\
# Proof: Phase a

Commit: `{sha}`

## `python3 -m unittest -v tests 2>&1`

exit 0

````text
test_one ... ok
Ran 1 test
````

## `grep -c x notes.txt`

exit 0

````text
3
````
"""


@unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
class BrowserTests(SharedChrome, ServerFixture):
    """The real page in headless Chrome, one Chrome for the class. load() takes the
    DOM once the page's scripts have run; it can't click, so state changes go through
    the API or files (LivePage clicks)."""

    def setUp(self):
        super().setUp()
        a = phase("a", checks=("test -f README.md",), proof=("python3 -m unittest -v tests 2>&1",
                                                             "grep -c x notes.txt"))
        b = phase("b", deps=("a",), proof=("echo 'b & c' > /dev/null",)).replace(
            "## Out of scope", "## Rollout notes\nShip on a Tuesday.\n\n## Out of scope")
        c = phase("c", deps=("a", "b"), lands="false", done="- it is tried\n- it is measured")
        self.d = self.write_nebula([a, b, c])
        self.neb = quasar.Nebula("demo")
        state = self.neb.synced_state(self.neb.load_spec()[1])
        state["phases"]["a"].update(status="passed", commit="1234567890" * 4, note="a.py exists now.",
                                    counts={"checks": 3, "failed_reviews": 1, "rebases": 0,
                                            "spec_defects": 0})
        self.neb.save_state(state)
        self.assertEqual(self.run_cli("set", "demo", "b", "spec-defect", "--note",
                                      "Done when asks for two things that conflict.")[0], 0)
        self.neb.reviews_dir.mkdir()
        (self.neb.reviews_dir / "a.md").write_text(f"Verdict: pass at {'1234567890' * 4}\n\n{REVIEW}")
        self.neb.proofs_dir.mkdir()
        (self.neb.proofs_dir / "a.md").write_text(PROOF.format(sha="1234567890" * 4))
        view.add_comment(self.neb, "Is this enough?", "Do a.", "Phase 1: Phase a › Goal")

    def load(self, base=None, profile=None):
        """The page's DOM after its scripts ran, and its text without tags. Pass a
        profile from self.chrome.context(self) to keep localStorage between loads;
        without one, each load starts with no storage."""
        base = base or self.serve()
        dom = self.chrome.dump_dom(base + "/", profile or self.chrome.context(self))
        self.assertIn('id="overview"', dom)
        text = html.unescape(re.sub(r"<[^>]+>", " ", self.body(dom)))
        return dom, re.sub(r"\s+", " ", text)

    def body(self, dom):
        """The DOM without the page's own scripts and styles."""
        return re.sub(r"(?s)<(script|style)\b.*?</\1>", "", dom)

    def section(self, dom, sid):
        """The HTML of the element with this id, up to the next section at any depth."""
        start = dom.index(f'id="{sid}"')
        return dom[start:dom.find("<section", start + 1) % (len(dom) + 1)]

    def test_page_opens_on_the_overview_and_what_needs_you(self):
        dom, text = self.load()
        # the first screen: the title, the progress, what needs you and Approve, then the rest
        order = ["<h1>Demo nebula</h1>", 'class="progress frame"', 'id="needs-you"', ">Approve nebula</button>",
                 "<code>demo</code> · pull requests", 'id="goal"', 'class="graph', 'id="phase-a"']
        at = [dom.index(marker) for marker in order]
        self.assertEqual(at, sorted(at), order)
        self.assertIn('id="needs-you"', dom[dom.index('id="overview"'):dom.index('id="goal"')])
        progress = re.sub(r"<[^>]*>", " ", "<div " + dom[at[1]:dom.rindex("<section", 0, at[2])])
        self.assertEqual(re.sub(r"\s+", " ", progress).strip(), "1 of 3 phases passed Spec defect: 2 · Phase b")
        self.assertNotIn('class="chips"', self.section(dom, "overview"))
        self.assertIn("Demonstrate the scheduler.", self.section(dom, "goal"))
        needs = re.sub(r"<[^>]+>", "", self.section(dom, "needs-you"))
        self.assertIn("Approve the nebula.", needs)
        self.assertIn("1 open comment.", needs)
        self.assertIn("Phase 2: Phase b is a spec defect. Done when asks for two things that conflict.", needs)
        self.assertNotIn("Nothing needs you", needs)
        # the open comment's card is in the rail
        self.assertIn("Comments (1)", text)
        self.assertIn("Phase 1: Phase a › Goal", text)

    def test_nothing_is_missing_and_agent_detail_is_collapsed(self):
        dom, text = self.load()
        files = [self.d / "nebula.md"] + sorted((self.d / "phases").glob("*.md"))
        headings = [h for f in files for h in re.findall(r"(?m)^## (.+)$", f.read_text())]
        self.assertIn("Rollout notes", headings)
        for heading in headings:
            self.assertRegex(dom, rf"<h[23]>{re.escape(heading)}</h[23]>")
        _, phases, _, _ = self.neb.load_spec()
        for command in ["test -f README.md"] + [c for p in phases.values() for c in p["checks"] + p["proof"]]:
            self.assertIn(command, text)
        self.assertIn("Ship on a Tuesday.", text)
        boxes = re.findall(r"<details[^>]*>\s*<summary>(.*?)</summary>", dom)
        agent = re.findall(r'<details class="agent"[^>]*>', dom)
        self.assertEqual(len(agent), 4)              # the nebula's and each phase's
        self.assertTrue(all(" open" not in tag for tag in re.findall(r"<details[^>]*>", dom)))
        self.assertIn("Agent details: 1 check, 1 validation warning, decisions", boxes)
        self.assertIn("Agent details: context, contracts, out of scope, 1 check, 2 proof commands", boxes)
        self.assertIn("Agent details: context, contracts, rollout notes, out of scope, 1 proof command", boxes)
        # the unknown section and the commands are inside the phase's agent details
        card = dom[dom.index('id="phase-b"'):dom.index('id="phase-c"')]
        detail = card[card.index('<details class="agent"'):]
        self.assertIn('id="phase-b-rollout-notes"', detail)
        self.assertIn('id="phase-b-proof-commands"', detail)
        self.assertNotIn('id="phase-b-done-when"', detail)
        # human-layer sections are open, under their phase card
        self.assertIn('<section id="phase-c-done-when" class="human"', card + dom[dom.index('id="phase-c"'):])
        self.assertIn("does not land", self.section(dom, "phase-c"))

    def test_review_and_proof_results(self):
        dom, text = self.load()
        self.assertIn("Handoff: a.py exists now.", text)
        self.assertIn("Took: 3 checks, 1 failed review", text)
        self.assertNotIn("0 rebases", text)
        review = self.section(dom, "phase-a-review")
        self.assertIn("✓ <strong>Passed</strong> at <code>1234567890</code>", review)
        self.assertIn("✓ <strong>Pass:</strong> Status shows the approval: status prints "
                      "'approval: current' on its second line.", review)
        self.assertIn("✗ <strong>Fail:</strong> Report saved on exit 1: nothing is saved, as asked.", review)
        self.assertIn("<strong>Proof:</strong> ✓ the output shows the report file and its verdict line.",
                      review)
        rest = review[review.index("<details"):]
        self.assertIn("<summary>Rest of the report</summary>", rest)
        self.assertIn("Mention the report in the README.", rest)
        self.assertNotIn("VERDICT", review)
        proof = self.section(dom, "phase-a-proof")
        self.assertIn("Captured at <code>1234567890</code>", proof)
        self.assertIn("<summary>✓ exit 0: <code>python3 -m unittest -v tests 2&gt;&amp;1</code></summary>", proof)
        self.assertIn("<summary>✓ exit 0: <code>grep -c x notes.txt</code></summary>", proof)
        self.assertIn("test_one ... ok\nRan 1 test", proof)
        self.assertNotIn('id="phase-b-review"', dom)    # no review or proof yet: none shown
        self.assertNotIn('id="phase-b-proof"', dom)

    def test_approve_button_approved_and_changed(self):
        dom, text = self.load()
        self.assertIn(">Approve nebula</button>", self.section(dom, "needs-you"))
        approval = json.loads(self.approve(self.serve())[1])
        dom, text = self.load()
        needs = self.section(dom, "needs-you")
        self.assertNotIn("<button", needs)
        self.assertIn("✓ Approved", needs)
        self.assertIn(f'<time datetime="{approval["at"]}">', needs)
        self.assertNotIn("Approve the nebula", needs)
        path = self.d / "phases" / "03-c.md"
        path.write_text(path.read_text().replace("it is measured", "it is measured twice"))
        dom, text = self.load()
        needs = self.section(dom, "needs-you")
        self.assertIn(">Approve nebula</button>", needs)
        self.assertIn("The spec changed since you approved it", needs)
        self.assertIn("changed since you approved", needs)

    def test_nothing_needs_you(self):
        self.run_cli("set", "demo", "b", "pending")
        view.set_resolved(self.neb, "c1", True)
        quasar.approve_nebula(self.neb, self.neb.fingerprint())
        dom, text = self.load()
        self.assertIn("Nothing needs you right now.", self.section(dom, "needs-you"))
        self.assertIn('id="needs-you" class="human quiet"', dom)
        self.assertIn("Comments", text)
        self.assertNotIn("Comments (", text)

    def test_first_visit_shows_no_change_marks(self):
        dom, text = self.load()
        self.assertNotIn("changed-mark", self.body(dom))
        self.assertNotIn("Mark all seen", text)

    def test_edited_section_is_marked_on_the_next_visit(self):
        base = self.serve()
        profile = self.chrome.context(self)
        dom, _ = self.load(base, profile)
        self.assertNotIn("changed-mark", self.body(dom))
        path = self.d / "phases" / "03-c.md"
        path.write_text(path.read_text().replace("it is measured", "it is measured twice"))
        dom, text = self.load(base, profile)
        dom = self.body(dom)
        marked = re.findall(r'<section id="([^"]+)"[^>]*class="[^"]*\bchanged\b', dom)
        self.assertEqual(marked, ["phase-c-done-when"])
        self.assertEqual(dom.count('class="changed-mark"'), 1)
        self.assertIn('class="changed-mark"', self.section(dom, "phase-c-done-when"))
        self.assertIn("1 section changed since you last looked. Hide edits Mark all seen", text)
        self.assertIn("it is measured twice", text)

    def test_edits_are_shown_in_place_and_one_bar_per_card(self):
        base = self.serve()
        profile = self.chrome.context(self)
        self.load(base, profile)
        path = self.d / "phases" / "03-c.md"
        path.write_text(path.read_text().replace("it is tried", "it is shipped").replace(
            "Do c.", "Do c carefully."))
        dom, _ = self.load(base, profile)
        dom = self.body(dom)
        self.assertIn('<del class="removed" title="Removed since you last looked">tried</del>', dom)
        self.assertEqual(re.findall(r'<section id="([^"]+)"[^>]*class="[^"]*\bhas-changes\b', dom), ["phase-c"])
        self.assertEqual(sorted(re.findall(r'<section id="([^"]+)"[^>]*class="[^"]*\bchanged\b', dom)),
                         ["phase-c-done-when", "phase-c-goal"])

    def test_audit_page_safety_approve_button_sends_the_spec_on_screen(self):
        live = self.chrome.page(self.serve() + "/", self)
        approve = "document.querySelector('#overview .approval button')"
        live.wait_for(f"!!{approve}")
        self.assertEqual(live.eval("page.fingerprint"), self.neb.fingerprint())
        # the page stops refreshing, so an edit now stays off the screen
        live.eval("for (let i = setInterval(() => {}, 1e6); i > 0; i--) clearInterval(i);"
                  "window.confirm = () => true; window.alert = text => { window.alerted = text; }")
        path = self.d / "phases" / "03-c.md"
        path.write_text(path.read_text().replace("it is measured", "it is measured and deleted"))
        live.eval(f"{approve}.click()")
        live.wait_for("!!window.alerted")
        self.assertIn("the spec changed since the page loaded", live.eval("window.alerted"))
        self.assertNotIn("approval", self.neb.load_state())
        self.assertNotIn("approved", [e["kind"] for e in view.load_events(self.neb)])
        # once the page shows the edit, the same button approves it
        live.eval("refresh(true)")
        live.wait_for(f"document.querySelector('#phase-c-done-when').textContent.includes('and deleted')")
        live.eval(f"window.confirm = () => true; {approve}.click()")
        live.wait_for("!!document.querySelector('#overview .approval.ok')")
        self.assertEqual(self.neb.load_state()["approval"]["fingerprint"], self.neb.fingerprint())
        self.assertEqual([e["kind"] for e in view.load_events(self.neb)], ["approved"])

    def test_audit_page_safety_change_marks_survive_a_viewer_restart(self):
        def start():
            server = view.make_server(self.neb, *quasar.viewer_hooks(self.neb, view))
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                      daemon=True)
            thread.start()
            return server, thread

        profile = self.chrome.context(self)
        first, thread = start()
        dom, _ = self.load(f"http://127.0.0.1:{first.server_port}", profile)
        self.assertNotIn("changed-mark", self.body(dom))
        self.assertTrue((self.neb.dir / "seen.json").exists())
        first.shutdown(), first.server_close(), thread.join()
        path = self.d / "phases" / "03-c.md"
        path.write_text(path.read_text().replace("it is measured", "it is measured twice"))
        second, thread = start()
        self.addCleanup(lambda: (second.shutdown(), second.server_close(), thread.join()))
        self.assertNotEqual(second.server_port, first.server_port)
        dom, text = self.load(f"http://127.0.0.1:{second.server_port}", profile)
        dom = self.body(dom)
        self.assertEqual(re.findall(r'<section id="([^"]+)"[^>]*class="[^"]*\bchanged\b', dom),
                         ["phase-c-done-when"])
        self.assertIn("1 section changed since you last looked.", text)

    def test_audit_page_safety_own_approve_and_comment_mark_nothing(self):
        base = self.serve()
        profile = self.chrome.context(self)
        dom, _ = self.load(base, profile)
        self.assertNotIn("changed-mark", self.body(dom))
        self.assertEqual(self.approve(base)[0], 200)
        self.assertEqual(self.call(base + "/api/comments", {"body": "Why?", "quote": "Do c.",
                                                           "section": "Phase 3: Phase c › Goal"})[0], 200)
        self.assertEqual(self.call(base + "/api/comments/c1/reply", {"body": "Still?"})[0], 200)
        self.assertEqual(self.call(base + "/api/comments/c1/resolve", {"resolved": True})[0], 200)
        dom, text = self.load(base, profile)
        self.assertIn("✓ Approved", text)
        self.assertIn("1 open comment.", text)
        self.assertNotIn("changed-mark", self.body(dom))
        self.assertNotIn("since you last looked", text)

    def test_a_running_nebula_does_not_look_edited(self):
        base = self.serve()
        profile = self.chrome.context(self)
        self.load(base, profile)
        self.assertEqual(self.run_cli("set", "demo", "b", "running")[0], 0)
        state = self.neb.load_state()
        state["phases"]["a"]["counts"]["checks"] = 9
        self.neb.save_state(state)
        dom, text = self.load(base, profile)
        self.assertNotIn("changed-mark", self.body(dom))
        self.assertIn("Took: 9 checks", text)

    def test_every_other_tab_starts_with_a_way_back_to_the_overview(self):
        live = self.chrome.page(self.serve() + "/#tab=phase-b", self)
        live.wait_for("!!document.querySelector('#phase-b') && !document.querySelector('#phase-b').hidden")
        self.assertEqual(live.eval("document.querySelector('#back').textContent"),
                         "← Overview· 1 of 3 passed · 1 spec defect · 3 things need you")
        link = live.eval("(() => { const a = document.querySelector('#back a'); a.focus(); return [a.tagName, "
                         "a.getAttribute('href'), a.getBoundingClientRect().height, document.activeElement === a, "
                         "a.closest('#doc, .frame').id]; })()")
        self.assertEqual(link[:2], ["A", "./"])
        self.assertGreaterEqual(link[2], 32)
        self.assertTrue(link[3])                      # keyboard-reachable
        self.assertEqual(link[4], "back")             # page furniture, outside the comment-able text
        # above the phase card, and the overview has none
        self.assertTrue(live.eval("!!(document.querySelector('#back').compareDocumentPosition("
                                  "document.querySelector('#phase-b')) & Node.DOCUMENT_POSITION_FOLLOWING)"))
        live.eval("document.querySelector('#back a').click()")
        self.assertEqual(live.eval("[tab, location.hash, document.querySelector('#overview').hidden, "
                                   "document.querySelector('#phase-b').hidden, document.querySelector('#back').hidden]"),
                         ["overview", "", False, True, True])
        live.eval("setTab('all')")
        self.assertFalse(live.eval("document.querySelector('#back').hidden"))
        self.assertEqual(live.eval("getComputedStyle(document.querySelector('#tabbar')).position"), "sticky")

    def test_a_comment_on_the_old_request_text_finds_it_under_agent_details(self):
        path = self.d / "nebula.md"
        path.write_text(path.read_text().replace("## Goal", "## Request\n> (2026-01-02, the user) make the "
                                                 "scheduler show its work\n\n## Goal"))
        # as comments made when the Request was part of the Overview were stored
        view.add_comment(self.neb, "Which work?", "make the scheduler show its work", "Overview",
                         section_id="overview")
        live = self.chrome.page(self.serve() + "/", self)
        live.wait_for("typeof ranges !== 'undefined' && !!ranges.c2")
        self.assertEqual(live.eval("sectionNode(ranges.c2.startContainer).id"), "request")
        box = "document.querySelector('#request').closest('details')"
        self.assertEqual(live.eval(f"[{box}.className, {box}.open, {box}.querySelector('summary').textContent]"),
                         ["agent", False, "Agent details: request, 1 check, 1 validation warning, decisions"])
        live.eval("document.querySelector('.card[data-id=\"c2\"] .quote.jump').click()")
        self.assertTrue(live.eval(f"{box}.open"))
        self.assertNotIn("show its work", live.eval("document.querySelector('#overview').textContent"))

    def test_tabs_graph_and_comment_states(self):
        view.add_comment(self.neb, "Gone?", "words that are not there", "Phase 3: Phase c › Goal",
                         section_id="phase-c-goal")
        view.add_reply(self.neb, "c2", "Rewrote it.", author="agent")
        view.add_comment(self.neb, "Fixed already", "Demonstrate", "Goal")
        view.add_reply(self.neb, "c3", "Done.", author="agent")
        view.set_resolved(self.neb, "c3", True)
        dom, text = self.load()
        body = self.body(dom)
        tabs = re.findall(r'<button role="tab"[^>]*>(.*?)</button>', body)
        self.assertEqual([re.sub(r"<[^>]+>", "", t) for t in tabs],
                         ["Overview", "1 · Phase a1", "2 · Phase b", "3 · Phase c1", "All"])
        # the overview tab is shown; phase cards are in the page but hidden
        self.assertRegex(body, r'<section id="phase-a" class="human card" data-path="[^"]+" data-tab="phase-a" hidden')
        self.assertNotRegex(body, r'<section id="overview"[^>]* hidden')
        # the graph: a node per phase, an edge per dependency
        self.assertEqual(len(re.findall(r'<g class="node', body)), 3)
        self.assertEqual(len(re.findall(r'<path class="edge"', body)), 3)
        self.assertIn('<g class="node nolands" data-status="pending"', body)
        self.assertIn("Pending · does not land", re.sub(r"<[^>]+>", "", body))
        # the dependencies: c depends on a and b, so its node is in the last row
        rows = {m[0]: float(m[1]) for m in re.findall(r'<title>Phase \d: Phase (\w)[^<]*</title><rect x="[^"]+" '
                                                      r'y="([^"]+)"', body)}
        self.assertTrue(rows["a"] < rows["b"] < rows["c"], rows)
        # comment states, the rewritten text falls back to its section, resolved kept
        self.assertIn("No agent listening", text)
        self.assertIn("Send 1 comment to agent", text)
        self.assertIn("Not sent", text)
        self.assertIn("Agent replied", text)
        self.assertIn("This text has changed since you commented", text)
        self.assertIn("Resolved (1)", text)
        self.assertIn("Fixed already", text)


@unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
class ChromeTests(unittest.TestCase):
    """The Chrome the browser tests share."""

    def test_chrome_and_its_helpers_are_gone_after_close(self):
        def processes(profile):
            listing = subprocess.run(["ps", "-ww", "-A", "-o", "command="], capture_output=True, text=True,
                                     check=True, stdin=subprocess.DEVNULL).stdout
            return [line for line in listing.splitlines() if profile in line]

        chrome = Chrome()
        try:
            context = chrome.send("Target.createBrowserContext")["browserContextId"]
            page = "data:text/html,<p id=late></p><script>setTimeout(() => late.textContent = 'ran', 3000)</script>"
            self.assertIn('<p id="late">ran</p>', chrome.dump_dom(page, context))
            self.assertGreater(len(processes(chrome.profile)), 1)   # Chrome and its helpers
        finally:
            chrome.close()
        self.assertEqual(processes(chrome.profile), [])
        self.assertFalse(os.path.exists(chrome.profile))


class AgentEventTests(ServerFixture):
    def setUp(self):
        super().setUp()
        self.write_nebula([phase("a"), phase("b", deps=("a",))])
        self.neb = quasar.Nebula("demo")

    def test_send_hands_unsent_comments_to_the_agent_once(self):
        base = self.serve()
        self.assertEqual(self.call(base + "/api/send", {})[0], 400)    # nothing to send
        view.add_comment(self.neb, "Why?", "Show", "Goal")
        view.add_comment(self.neb, "And this?", "b", "Goal")
        view.add_reply(self.neb, "c2", "Because.", author="agent")    # the agent spoke last
        code, body = self.call(base + "/api/send", {})
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["ids"], ["c1"])
        self.assertEqual(self.call(base + "/api/send", {})[0], 400)    # already sent
        state = json.loads(self.call(base + "/api/state")[1])
        self.assertFalse(state["listening"])
        self.assertEqual([(e["kind"], e["delivered"]) for e in state["events"]], [("comments", None)])
        events = view.take_events(self.neb)
        self.assertEqual([e["ids"] for e in events], [["c1"]])
        self.assertEqual(view.take_events(self.neb), [])               # delivered once
        out = view.format_events(self.neb, events)
        self.assertIn("the user sent 1 comment", out)
        self.assertIn("you (", out)
        self.assertIn("Why?", out)
        # a reply after sending makes the comment unsent again
        view.add_reply(self.neb, "c1", "Also this.")
        self.assertEqual(json.loads(self.call(base + "/api/send", {})[1])["ids"], ["c1"])

    def test_approval_is_an_event(self):
        base = self.serve()
        self.assertEqual(self.approve(base)[0], 200)
        events = view.take_events(self.neb)
        self.assertEqual([e["kind"] for e in events], ["approved"])
        self.assertIn("Start the quasar:run skill for demo now.", view.format_events(self.neb, events))

    def test_wait_prints_the_next_event_and_shows_as_listening(self):
        code, out = self.run_cli("view", "demo", "--wait")
        self.assertEqual(code, 1)
        self.assertIn("isn't open", out)
        code, url = self.run_cli("view", "demo", "--no-open")
        self.addCleanup(lambda: self.run_cli("view", "demo", "--stop"))
        url = url.strip()
        waiter = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "quasar.py"), "view", "demo", "--wait"], cwd=self.repo,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: waiter.poll() is None and waiter.kill())
        for _ in range(50):
            if json.loads(self.call(url + "api/state")[1])["listening"]:
                break
            time.sleep(0.1)
        self.assertTrue(json.loads(self.call(url + "api/state")[1])["listening"])
        view.add_comment(self.neb, "Tighten this.", "Show", "Goal")
        self.assertEqual(self.call(url + "api/send", {})[0], 200)
        out, _ = waiter.communicate(timeout=20)
        self.assertEqual(waiter.returncode, 0)
        self.assertIn("the user sent 1 comment", out)
        self.assertIn("Tighten this.", out)
        self.assertFalse(json.loads(self.call(url + "api/state")[1])["listening"])
        self.assertTrue(json.loads(self.call(url + "api/state")[1])["events"][-1]["delivered"])


class CommentsAskTests(SharedChrome, ServerFixture):
    def setUp(self):
        super().setUp()
        self.write_nebula([phase("a", done="- the `run` command works\n- a < b & c")])
        self.neb = quasar.Nebula("demo")

    def ask(self, *argv):
        return self.run_cli("comments", "demo", "--ask", *argv)

    def section(self, sid):
        doc = view.build_doc(quasar.viewer_hooks(self.neb, view)[0], [])
        return next(s for s in doc["sections"] if s["id"] == sid)

    def test_asks_on_a_section_as_the_page_anchors_it(self):
        code, out = self.ask("phase-a-done-when", "the run command works", "Which run command?")
        self.assertEqual((code, out), (0, "c1\n"))
        [comment] = view.load_comments(self.neb)
        section = self.section("phase-a-done-when")
        self.assertEqual((comment["section_id"], comment["section"]), (section["id"], section["path"]))
        self.assertEqual(comment["quote"], "the run command works")
        self.assertFalse(comment["resolved"])
        self.assertEqual([(e["author"], e["body"]) for e in comment["thread"]], [("agent", "Which run command?")])
        self.assertFalse(view.awaiting_agent(comment))       # a question waiting for the person
        code, out = self.run_cli("comments", "demo")
        self.assertEqual(code, 0, out)
        self.assertIn("c1  open  Phase 1: Phase a › Done when", out)
        self.assertIn("agent (", out)

    def test_quote_is_matched_as_the_page_shows_it(self):
        self.assertEqual(self.ask("phase-a-done-when", "works a < b  &\nc", "Both?")[0], 0)

    def test_refuses_an_unknown_section(self):
        code, out = self.ask("phase-z-done-when", "the run command works", "Which?")
        self.assertEqual(code, 1)
        self.assertIn("no section 'phase-z-done-when' on the page", out)
        self.assertEqual(view.load_comments(self.neb), [])

    def test_refuses_a_quote_missing_from_the_section(self):
        for quote in ("the `run` command", "Do a."):      # markdown source; another section's text
            code, out = self.ask("phase-a-done-when", quote, "Which?")
            self.assertEqual(code, 1, quote)
            self.assertIn("is not in the text the page shows for section 'phase-a-done-when'", out)
        self.assertEqual(view.load_comments(self.neb), [])

    def test_cannot_be_combined_with_reply_or_resolve(self):
        for extra in (["--reply", "c1", "ok"], ["--resolve", "c1"]):
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as raised:
                quasar.main(["comments", "demo", "--ask", "goal", "x", "y", *extra])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("--ask can't be combined with --reply or --resolve", err.getvalue())

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
    def test_page_highlights_the_asked_quote(self):
        self.assertEqual(self.ask("phase-a-done-when", "the run command works", "Which run command?")[0], 0)
        live = self.chrome.page(self.serve() + "/#tab=phase-a", self)
        live.wait_for("typeof ranges !== 'undefined' && !!ranges.c1")
        self.assertEqual(live.eval("ranges.c1.toString()"), "the run command works")
        self.assertEqual(live.eval("sectionNode(ranges.c1.startContainer).id"), "phase-a-done-when")


PLAN_NEBULA_MD = """\
---
title: Plan nebula
---
## Goal
Show the plan.

## Out of scope
Anything else.

## Constraints
- Keep it small.

## Decisions
- 2026-01-01: Keep `a` small.
- 2026-01-02: Both `a` and `b` read one config
  file, written once by `a`.
- 2026-01-03: The page opens dark.
- 2026-01-04: Applied lesson L1: `a` goes first.
- 2026-01-05: Went against lesson L2: no experiment.
- 2026-01-06: Use a red button on `b`.
- 2026-01-07: "Use a red button" is superseded: the button is blue.
"""


class PlanViewTests(SharedChrome, ServerFixture):
    """Phase tabs and the Overview as a plan to check before approving."""

    def setUp(self):
        super().setUp()
        a = phase("a").replace("- New: a works", "- New: a works\n- You'll notice: a banner\n- Moved: the old flag")
        b = phase("b", deps=("a",)).replace("- New: b works", "- Changed: b's output\n- Removed: the b cache")
        c = phase("c", deps=("a",)).replace("## Deliverables\n- New: c works\n\n", "")
        self.d = self.write_nebula([a, b, c])
        (self.d / "nebula.md").write_text(PLAN_NEBULA_MD)
        self.neb = quasar.Nebula("demo")

    def sections(self, comments=()):
        doc = view.build_doc(lambda open_comments: quasar.nebula_page(self.neb, open_comments), list(comments))
        return doc, {s["id"]: s for s in doc["sections"]}

    def entries(self, section):
        return [view.visible_text(li) for li in re.findall(r"(?s)<li>(.*?)</li>", section["html"])]

    def test_overview_order_whatever_the_heading_order(self):
        doc, _ = self.sections()
        top = [s["id"] for s in doc["sections"] if not s["parent"]]
        self.assertEqual(top, ["overview", "needs-you", "goal", "constraints", "delivers", "decided", "out-of-scope",
                               "warnings", "decisions", "phase-a", "phase-b", "phase-c"])
        kinds = {s["id"]: s["kind"] for s in doc["sections"]}
        self.assertEqual([kinds[i] for i in top[:7]], ["human"] * 7)
        self.assertEqual((kinds["warnings"], kinds["decisions"]), ("agent", "agent"))

    def test_phase_sections_in_order_with_out_of_scope_under_agent_details(self):
        doc, by_id = self.sections()
        children = [(s["id"], s["kind"]) for s in doc["sections"] if s["parent"] == "phase-a"]
        self.assertEqual(children, [("phase-a-goal", "human"), ("phase-a-deliverables", "human"),
                                    ("phase-a-decided", "human"), ("phase-a-done-when", "human"),
                                    ("phase-a-context", "agent"), ("phase-a-contracts", "agent"),
                                    ("phase-a-out-of-scope", "agent"), ("phase-a-proof-commands", "agent")])
        # a phase without Deliverables shows none, and nothing names it in Decisions
        self.assertEqual([s["id"] for s in doc["sections"] if s["parent"] == "phase-c" and s["kind"] == "human"],
                         ["phase-c-goal", "phase-c-done-when"])
        # the card's facts line counts the deliverables
        self.assertIn("· 3 deliverables", view.visible_text(by_id["phase-a"]["html"]))
        self.assertNotIn("deliverable", view.visible_text(by_id["phase-c"]["html"]))

    def test_deliverables_show_kind_labels_and_text_as_written(self):
        _, by_id = self.sections()
        html_ = by_id["phase-a-deliverables"]["html"]
        items = re.findall(r'<li data-kind="([^"]+)"><span class="kind">([^<]+)</span> (.*?)</li>', html_)
        self.assertEqual([(k, html.unescape(label), text) for k, label, text in items],
                         [("new", "New", "a works"), ("notice", "You'll notice", "a banner"),
                          ("moved", "Moved", "the old flag")])
        self.assertEqual(by_id["phase-a-deliverables"]["path"], "Phase 1: Phase a › Deliverables")

    def test_what_this_nebula_delivers_lists_every_phase_notice_last(self):
        _, by_id = self.sections()
        items = [view.visible_text(li) for li in re.findall(r"(?s)<li[^>]*>(.*?)</li>", by_id["delivers"]["html"])]
        self.assertEqual(items, ["New Phase 1 a works", "Moved Phase 1 the old flag", "Changed Phase 2 b's output",
                                 "Removed Phase 2 the b cache", "You'll notice Phase 1 a banner"])
        self.assertIn('data-kind="notice"', by_id["delivers"]["html"].split("</li>")[-2])

    def test_what_this_nebula_delivers_is_absent_without_deliverables(self):
        for path in (self.d / "phases").glob("*.md"):
            text = path.read_text()
            path.write_text(re.sub(r"## Deliverables\n(?:- .*\n)+\n", "", text))
        _, by_id = self.sections()
        self.assertNotIn("delivers", by_id)
        self.assertNotIn("phase-a-deliverables", by_id)

    def test_decided_for_you_by_phase_and_on_the_overview(self):
        _, by_id = self.sections()
        self.assertEqual(self.entries(by_id["phase-a-decided"]),
                         ["2026-01-01: Keep a small.",
                          "2026-01-02: Both a and b read one config file, written once by a."])
        self.assertEqual(self.entries(by_id["phase-b-decided"]),       # named by two phases: on both
                         ["2026-01-02: Both a and b read one config file, written once by a."])
        self.assertNotIn("phase-c-decided", by_id)
        self.assertEqual(self.entries(by_id["decided"]),
                         ["2026-01-03: The page opens dark.",
                          '2026-01-07: "Use a red button" is superseded: the button is blue.'])
        self.assertEqual(by_id["phase-a-decided"]["path"], "Phase 1: Phase a › Decided for you")
        self.assertEqual(by_id["decided"]["path"], "Decided for you")
        # the full log keeps every entry, folded under Agent details
        self.assertEqual(len(self.entries(by_id["decisions"])), 7)
        self.assertEqual((by_id["decisions"]["kind"], by_id["decisions"]["parent"]), ("agent", None))

    def test_decided_for_you_rules(self):
        entries = quasar.decided_for_you(textwrap.dedent("""\
            Some prose first.
            - 2026-02-01: A multi-line entry about `x`
              and its second line,
            with a lazy third.
            - 2026-02-02: Applied lesson L3: about `x`.
            - Went against lesson L4.
            - 2026-02-03: The “first plan” is about `y`.
            - 2026-02-04 (late): Opening words "The “first plan”" are superseded here.
            - 2026-02-05: "Applied lesson" in quotes is not about planning.
            """), ["x", "y"])
        self.assertEqual(entries, [
            ("- 2026-02-01: A multi-line entry about `x`\n  and its second line,\nwith a lazy third.", {"x"}),
            ('- 2026-02-04 (late): Opening words "The “first plan”" are superseded here.', set()),
            ('- 2026-02-05: "Applied lesson" in quotes is not about planning.', set())])
        self.assertEqual(quasar.decided_for_you("", ["x"]), [])

    def test_new_ids_never_take_an_existing_one(self):
        path = self.d / "nebula.md"
        path.write_text(path.read_text().replace("## Decisions", "## Decided\nBy hand.\n\n## Decisions"))
        phase_a = self.d / "phases" / "01-a.md"
        phase_a.write_text(phase_a.read_text().replace("## Out of scope", "## Decided\nMine.\n\n## Out of scope"))
        _, by_id = self.sections()
        self.assertEqual((by_id["decided"]["kind"], by_id["decided"]["path"]), ("agent", "Decided"))
        self.assertEqual((by_id["decided-2"]["kind"], by_id["decided-2"]["path"]), ("human", "Decided for you"))
        self.assertEqual((by_id["phase-a-decided"]["kind"], by_id["phase-a-decided"]["path"]),
                         ("agent", "Phase 1: Phase a › Decided"))
        self.assertEqual((by_id["phase-a-decided-2"]["kind"], by_id["phase-a-decided-2"]["path"]),
                         ("human", "Phase 1: Phase a › Decided for you"))

    def test_existing_sections_keep_their_html(self):
        _, by_id = self.sections()
        for sid, parts in (("phase-a-goal", ["### Goal", "Do a."]), ("phase-a-done-when", ["### Done when", "- it works"]),
                           ("phase-a-out-of-scope", ["### Out of scope", "Everything else."]),
                           ("out-of-scope", ["## Out of scope", "Anything else."]),
                           ("decisions", ["## Decisions", quasar.sections(PLAN_NEBULA_MD)["decisions"]])):
            self.assertEqual(by_id[sid]["html"], "\n".join(view.md_to_html(p) for p in parts), sid)

    def test_planner_questions_come_first_in_needs_you(self):
        view.ask(self.neb, quasar.viewer_hooks(self.neb, view)[0], "phase-a-goal", "Do a.", "Which a?\nMore detail.")
        view.add_comment(self.neb, "Why?", "Show the plan.", "Goal", section_id="goal")
        doc, by_id = self.sections(view.load_comments(self.neb))
        self.assertEqual(doc["needs_you"], ["1 question from the planner", "approve the nebula", "1 open comment"])
        needs = by_id["needs-you"]["html"]
        self.assertTrue(view.visible_text(needs).startswith(
            "Needs you The planner asks on Phase 1: Phase a › Goal: Which a? Answer it "), needs)
        self.assertIn('<a href="#comment=c1"', needs)
        self.assertIn("1 open comment.", view.visible_text(needs))
        view.ask(self.neb, quasar.viewer_hooks(self.neb, view)[0], "goal", "Show the plan.", "Whose plan?")
        self.assertEqual(self.sections(view.load_comments(self.neb))[0]["needs_you"][0], "2 questions from the planner")
        # once the person answers, it waits for the agent like any open comment
        view.add_reply(self.neb, "c1", "The first one.")
        view.set_resolved(self.neb, "c3", True)
        doc, by_id = self.sections(view.load_comments(self.neb))
        self.assertEqual(doc["needs_you"], ["approve the nebula", "2 open comments"])
        self.assertNotIn("planner asks", by_id["needs-you"]["html"])

    def live(self, tab=""):
        live = self.chrome.page(self.serve() + "/" + (f"#tab={tab}" if tab else ""), self)
        live.wait_for("typeof page !== 'undefined' && page.sections.length > 0 && !!document.querySelector('#overview')")
        return live

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
    def test_browser_phase_tab_is_the_plan_in_order(self):
        live = self.live("phase-a")
        shown = live.eval("""[...document.querySelectorAll('#phase-a > :not(details)')].filter(n => n.offsetParent)
                               .map(n => n.id || n.tagName.toLowerCase() + '.' + n.className)""")
        self.assertEqual(shown, ["h2.", "ul.chips", "phase-a-goal", "phase-a-deliverables", "phase-a-decided",
                                 "phase-a-done-when"])
        agent = live.eval("[...document.querySelectorAll('#phase-a > details.agent > section')].map(n => n.id)")
        self.assertEqual(agent, ["phase-a-context", "phase-a-contracts", "phase-a-out-of-scope", "phase-a-proof-commands"])
        self.assertFalse(live.eval("document.querySelector('#phase-a > details.agent').open"))
        items = live.eval("[...document.querySelectorAll('#phase-a-deliverables li')].map(li => "
                          "[li.dataset.kind, li.querySelector('.kind').textContent, li.textContent])")
        self.assertEqual(items, [["new", "New", "New a works"], ["notice", "You'll notice", "You'll notice a banner"],
                                 ["moved", "Moved", "Moved the old flag"]])
        # a You'll notice item looks different from the others
        look = live.eval("[...document.querySelectorAll('#phase-a-deliverables li')].map(li => "
                         "getComputedStyle(li).backgroundColor + getComputedStyle(li.firstChild).backgroundColor)")
        self.assertNotEqual(look[1], look[0])
        self.assertEqual(look[0], look[2])
        decided = live.eval("[...document.querySelectorAll('#phase-a-decided li')].map(li => li.textContent)")
        self.assertEqual(len(decided), 2)
        self.assertIn("Done when", live.eval("document.querySelector('#phase-a-done-when').textContent"))

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
    def test_browser_overview_order_and_decisions_folded(self):
        live = self.live()
        shown = live.eval("""[...document.querySelectorAll('#doc > *')].filter(n => n.offsetParent)
                               .map(n => n.id || n.className)""")
        self.assertEqual(shown, ["overview", "goal", "constraints", "delivers", "decided", "graph", "out-of-scope",
                                 "agent"])
        self.assertEqual(live.eval("document.querySelector('#decisions').closest('details').dataset.key"),
                         "agent-nebula")
        decided = live.eval("document.querySelector('#decided').textContent")
        self.assertIn("The page opens dark.", decided)
        self.assertNotIn("2026-01-06", decided)            # superseded
        self.assertNotIn("Applied lesson", decided)

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
    def test_browser_planner_question_link_opens_the_thread(self):
        view.ask(self.neb, quasar.viewer_hooks(self.neb, view)[0], "phase-b-goal", "Do b.", "Which b?")
        live = self.live()
        live.wait_for("!!document.querySelector('#needs-you a[href=\"#comment=c1\"]') && !!ranges.c1")
        first = live.eval("document.querySelector('#needs-you li').textContent")
        self.assertEqual(first, "The planner asks on Phase 2: Phase b › Goal: Which b? Answer it")
        live.eval("document.querySelector('#needs-you a[href=\"#comment=c1\"]').click()")
        self.assertEqual(live.eval("[active, tab, location.hash, activeMark.has(ranges.c1), "
                                   "document.querySelector('.card[data-id=\"c1\"]').classList.contains('active')]"),
                         ["c1", "phase-b", "#tab=phase-b", True, True])
        # the planner started the thread, so its card says it asks; the cursor waits in its reply box
        self.assertEqual(live.eval("document.querySelector('.card[data-id=\"c1\"] .state').textContent"), "Agent asks")
        self.assertTrue(live.eval("document.activeElement === document.querySelector('.card[data-id=\"c1\"] textarea')"))

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
    def test_browser_answer_it_on_a_phone_shows_the_thread_under_the_document(self):
        view.ask(self.neb, quasar.viewer_hooks(self.neb, view)[0], "phase-b-goal", "Do b.", "Which b?")
        live = self.live()
        live.send("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1,
                                                         "mobile": True})
        live.wait_for("!!document.querySelector('#needs-you a[href=\"#comment=c1\"]') && !!ranges.c1")
        live.eval("document.querySelector('#needs-you a[href=\"#comment=c1\"]').click()")
        self.assertEqual(live.eval("tab"), "phase-b")
        self.assertTrue(live.eval("document.activeElement === document.querySelector('.card[data-id=\"c1\"] textarea')"))
        live.wait_for("(() => { const r = document.querySelector('.card[data-id=\"c1\"]').getBoundingClientRect(); "
                      "return r.top < innerHeight && r.bottom > 0; })()")

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
    def test_browser_deliverable_labels_stay_out_of_quotes(self):
        live = self.live()
        quote = live.eval("(() => { const li = document.querySelector('#delivers li'); const r = new Range(); "
                          "r.selectNodeContents(li); getSelection().removeAllRanges(); getSelection().addRange(r); "
                          "return getSelection().toString().trim(); })()")
        self.assertEqual(quote, "a works")
        self.assertNotIn("Phase 1", live.eval("textMap(document.querySelector('#delivers')).text"))

    def test_needs_you_says_what_to_do_about_open_comments_as_they_stand(self):
        view.add_comment(self.neb, "Why?", "Show the plan.", "Goal", section_id="goal")
        needs = lambda: view.visible_text(self.sections(view.load_comments(self.neb))[1]["needs-you"]["html"])
        self.assertIn("1 open comment. Send it to your agent with the Send button above the comments", needs())
        view.send_comments(self.neb)
        self.assertIn("1 open comment. Your agent answers when it next listens", needs())
        view.add_reply(self.neb, "c1", "Because.", author="agent")
        view.add_comment(self.neb, "And?", "Show the plan.", "Goal", section_id="goal")
        self.assertIn("2 open comments. 1 not sent yet: send it to your agent", needs())
        self.assertIn("; 1 answered: read the agent's reply, then answer or resolve it.", needs())

    def test_nothing_needs_you_once_every_phase_passed(self):
        quasar.approve_nebula(self.neb, self.neb.fingerprint())
        _, by_id = self.sections()
        self.assertIn("Nothing needs you right now.", by_id["needs-you"]["html"])
        state = self.neb.load_state()
        for pid in "abc":
            state["phases"].setdefault(pid, {})["status"] = "passed"
        self.neb.save_state(state)
        _, by_id = self.sections()
        self.assertIn("Nothing needs you: every phase passed.", by_id["needs-you"]["html"])


def past_nebula(folder, runs):
    """A finished nebula in `folder`: one landed phase per (Done-when items, minutes,
    reviews) in `runs`, with its phase file and ledger events."""
    (folder / "phases").mkdir(parents=True)
    lines, clock = [], 1_767_000_000

    def stamp(at):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
    for i, (items, minutes, reviews) in enumerate(runs, 1):
        pid = f"p{i}"
        (folder / "phases" / f"{i:02d}-{pid}.md").write_text(
            phase(pid, done="\n".join(f"- check {n}" for n in range(items))).replace("Phase p", "Secret phase p"))
        lines.append({"ts": stamp(clock), "event": "start", "phase": pid})
        lines += [{"ts": stamp(clock + 60), "event": "review", "phase": pid, "verdict": "fail"}] * reviews
        lines.append({"ts": stamp(clock + 120), "event": "start", "phase": pid})   # a restart
        lines.append({"ts": stamp(clock + int(minutes * 60)), "event": "land", "phase": pid, "outcome": "landed"})
        clock += 100_000
    (folder / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines) + "not json\n")


class EffortTests(Fixture):
    def setUp(self):
        super().setUp()
        quasar._effort_cache.clear()
        self.write_nebula([phase("a", done="- one\n- two"), phase("b", deps=("a",), done="- one\n- two\n- three\n- four")])
        self.neb = quasar.Nebula("demo")
        self.root = self.neb.dir.parent

    def facts(self, pid):
        page = quasar.nebula_page(self.neb)
        card = next(s for s in page["sections"] if s["id"] == f"phase-{pid}")
        return card["parts"][1]["chips"][0]["text"]

    def test_median_time_and_reviews_of_the_size_group(self):
        past_nebula(self.root / "secret-project", [(2, 30, 1), (3, 40, 1), (1, 52, 2), (2, 60, 3), (3, 70, 2)])
        self.assertTrue(self.facts("a").endswith("· about 50 min and 2 review rounds, going by 5 past phases here"))
        self.assertNotIn("about", self.facts("b"))              # 4 Done-when items: no past phase that size

    def test_size_groups(self):
        past_nebula(self.root / "small", [(3, 10, 0)] * 5)
        past_nebula(self.root / "medium", [(4, 100, 1), (6, 100, 1), (5, 100, 1), (4, 100, 1), (6, 100, 1)])
        past_nebula(self.root / "large", [(7, 300, 4)] * 5)
        groups = quasar.past_runs(self.neb)
        self.assertEqual({g: len(runs) for g, runs in groups.items()}, {"1-3": 5, "4-6": 5, "7+": 5})
        self.assertIn("about 10 min and 0 review rounds", self.facts("a"))
        self.assertIn("about 1 h 30 min and 1 review round,", self.facts("b"))
        self.assertEqual([quasar.size_group(n) for n in (0, 1, 3, 4, 6, 7, 30)],
                         ["1-3", "1-3", "1-3", "4-6", "4-6", "7+", "7+"])

    def test_nothing_below_five_past_phases(self):
        past_nebula(self.root / "first", [(2, 30, 1)] * 4)
        self.assertNotIn("about", self.facts("a"))
        self.assertNotIn("past phases", json.dumps(quasar.nebula_page(self.neb)))
        past_nebula(self.root / "second", [(2, 30, 1)])
        self.assertIn("going by 5 past phases here", self.facts("a"))

    def test_unreadable_phase_files_and_this_nebula_are_skipped(self):
        past_nebula(self.root / "other", [(2, 30, 1)] * 6)
        (self.root / "other" / "phases" / "01-p1.md").write_bytes(b"\xff\xfe not text")
        (self.root / "other" / "phases" / "02-p2.md").write_text("---\nid: p2\n")    # no closing fence
        self.assertEqual(len(quasar.past_runs(self.neb)["1-3"]), 4)
        self.assertNotIn("about", self.facts("a"))
        # the nebula's own landed phases never count
        past_nebula(self.root / "mine", [(2, 30, 1)])
        (self.neb.dir / "ledger.jsonl").write_text((self.root / "mine" / "ledger.jsonl").read_text().replace("p1", "a"))
        shutil.rmtree(self.root / "mine")
        self.assertNotIn("about", self.facts("a"))
        past_nebula(self.root / "more", [(2, 30, 1)])
        self.assertIn("going by 5 past phases here", self.facts("a"))

    def test_rounding(self):
        cases = [(52, 1, "about 50 min and 1 review round"), (55, 1.5, "about 1 h and 2 review rounds"),
                 (100, 2.4, "about 1 h 30 min and 2 review rounds"), (3, 0.5, "about 10 min and 1 review round"),
                 (44.9, 2.5, "about 40 min and 3 review rounds"), (134, 0, "about 2 h and 0 review rounds"),
                 (136, 1, "about 2 h 30 min and 1 review round")]
        for minutes, reviews, text in cases:
            self.assertEqual(quasar.effort_text(minutes * 60, reviews, 7), f"{text}, going by 7 past phases here")
        self.assertEqual(quasar.effort_text(3000, 1), "about 50 min and 1 review round, going by past phases here")

    def test_overview_total_rounds_once_and_only_when_every_phase_has_one(self):
        past_nebula(self.root / "past", [(2, 52, 1), (2, 52, 2)] * 3 + [(5, 52, 1), (5, 52, 2)] * 3)
        delivers = next(s for s in quasar.nebula_page(self.neb)["sections"] if s["id"] == "delivers")
        # each phase: 52 min and 1.5 reviews; shown alone that's "about 50 min and 2 review rounds"
        self.assertIn("about 50 min and 2 review rounds", self.facts("a"))
        self.assertEqual(delivers["parts"][1], {"live": "In all: about 1 h 30 min and 3 review rounds, "
                                                        "going by past phases here"})
        quasar._effort_cache.clear()
        shutil.rmtree(self.root / "past")
        past_nebula(self.root / "past", [(2, 52, 1)] * 5)
        delivers = next(s for s in quasar.nebula_page(self.neb)["sections"] if s["id"] == "delivers")
        self.assertFalse([p for p in delivers["parts"] if isinstance(p, dict) and "live" in p])

    def test_never_names_another_nebula_and_is_never_hashed(self):
        before = view.build_doc(lambda c: quasar.nebula_page(self.neb, c), [])
        past_nebula(self.root / "secret-project", [(2, 30, 1)] * 5 + [(5, 30, 1)] * 5)
        after = view.build_doc(lambda c: quasar.nebula_page(self.neb, c), [])
        self.assertIn("past phases here", json.dumps(after))
        self.assertNotIn("secret", json.dumps(after).lower())
        self.assertEqual([s["hash"] for s in before["sections"]], [s["hash"] for s in after["sections"]])
        self.assertNotEqual(before["hash"], after["hash"])

    def test_the_scan_is_kept_until_a_ledger_changes(self):
        past_nebula(self.root / "past", [(2, 30, 1)] * 5)
        with unittest.mock.patch.object(quasar, "_landed_runs", wraps=quasar._landed_runs) as scan:
            for _ in range(3):
                self.assertIn("going by 5 past phases", self.facts("a"))
            self.assertEqual(scan.call_count, 1)
            ledger = self.root / "past" / "ledger.jsonl"
            events = ledger.read_text().splitlines()
            more = [json.loads(e) for e in events[-5:-1]]
            ledger.write_text("\n".join(events) + "\n" + "\n".join(json.dumps({**e, "phase": "p6"}) for e in more) + "\n")
            os.utime(ledger, ns=(time.time_ns(), time.time_ns() + 10**9))
            (self.root / "past" / "phases" / "06-p6.md").write_text(phase("p6", done="- one"))
            self.assertIn("going by 6 past phases", self.facts("a"))
            self.assertEqual(scan.call_count, 2)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self._env = os.environ.get("QUASAR_HOME")
        os.environ["QUASAR_HOME"] = "/tmp/qhome"

    def tearDown(self):
        if self._env is None:
            os.environ.pop("QUASAR_HOME", None)
        else:
            os.environ["QUASAR_HOME"] = self._env

    WT = "/tmp/qhome/repo-1/demo/worktrees/a"

    def assert_blocked(self, commands, cwd=WT):
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(guard.violation(cmd, cwd))

    def assert_allowed(self, commands, cwd=WT):
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.violation(cmd, cwd))

    def test_blocks_push(self):
        self.assert_blocked(["git push", "git push origin HEAD", "git -C /some/dir push",
                             "cd /some/dir && git push", "git status; git push",
                             "true || git push", "git log | git push", "git status\ngit push",
                             "(git push)", "GIT_TRACE=1 git push", "/usr/bin/git push"])

    def test_blocks_pull_requests(self):
        self.assert_blocked(["gh pr create --fill", "gh pr merge 1", "gh -R o/r pr merge 1",
                             "gh pr -R o/r create", "gh pr merge --repo o/r 1"])

    def test_blocks_ref_and_branch_changes(self):
        self.assert_blocked(["git update-ref refs/heads/main HEAD"]
                            + [f"git branch {flag} x" for flag in sorted(guard.BRANCH_FLAGS)])

    def test_blocks_worktree_changes(self):
        self.assert_blocked(["git worktree remove x", "git worktree prune", "git worktree move a b",
                             "git worktree --force remove x"])

    def test_blocks_no_verify(self):
        self.assert_blocked(["git commit --no-verify -m x", "git push --no-verify",
                             "git rebase --no-verify main", "git -C . merge --no-verify x"])

    def test_blocks_commands_that_target_quasar_home(self):
        self.assert_blocked(["cd /tmp/qhome/r/demo/worktrees/a && git push",
                             "git -C /tmp/qhome/r/x push", "git -C $QUASAR_HOME/r/x push"],
                            cwd="/src/repo")

    def test_scheduler_may_open_a_pr_with_a_body_in_quasar_home(self):
        body = "/tmp/qhome/r/demo/scratch/pr.md"
        self.assert_allowed([f"gh pr create --base main --head quasar/demo --title T --body-file {body}",
                             f"gh pr create --body-file {body} && rm -f {body}",
                             "gh pr create --body-file $QUASAR_HOME/r/demo/scratch/pr.md"], cwd="/src/repo")
        # git commands that name QUASAR_HOME are still checked from anywhere.
        self.assert_blocked([f"gh pr create --body-file {body} && git -C /tmp/qhome/r/x push"],
                            cwd="/src/repo")

    def test_gh_in_or_into_quasar_home_is_still_blocked(self):
        self.assert_blocked(["gh pr create --fill", "gh pr merge 3"])
        self.assert_blocked(["cd /tmp/qhome/r/demo/worktrees/a && gh pr create --fill",
                             "cd '/tmp/qhome/r/demo/worktrees/a'; gh pr merge 3",
                             "pushd $QUASAR_HOME/r/demo/worktrees/a && gh pr create"], cwd="/src/repo")

    def test_quoted_text_and_heredocs_are_data(self):
        self.assert_allowed(['git commit -m "do not push this"', "git commit -m 'gh pr merge'",
                             "git commit -F - <<'EOF'\ngit push\nEOF",
                             "git commit -F - <<EOF\ngit branch -D x\nEOF\ngit log",
                             "git commit -m 'explain --no-verify'"])
        self.assert_blocked(["git commit -F - <<'EOF'\nmsg\nEOF\ngit push"])

    def test_allows_normal_work(self):
        self.assert_allowed(["git commit -am msg", "git rebase quasar/x", "git branch", "git log",
                             "git diff", "python3 /p/scripts/quasar.py check n p", "git status",
                             "git branch --show-current", "git add src/push.py", "git stash push",
                             "git log --grep push", "git checkout -b topic", "git worktree list",
                             "gh pr view 1", "echo push | git hash-object --stdin"])

    def test_known_gaps_are_not_caught(self):
        self.assert_allowed(["bash -c 'git push'", "eval git push",
                             "git -c k=v push", "git --git-dir=.git push", "git branch -Df x"])

    BLOCKED = ["git push", "gh pr create --fill", "gh pr merge 1", "git branch -D x",
               "git update-ref refs/heads/main HEAD", "git worktree remove x",
               "git commit --no-verify -m x"]

    def test_audit_guard_keywords_before_blocked_commands(self):
        for prefix in ["do", "then", "else", "{", "!", "if", "elif", "while", "until"]:
            self.assert_blocked([f"{prefix} {cmd}" for cmd in self.BLOCKED])
        self.assert_blocked(["for b in a; do git push; done", "if true; then git push; fi",
                             "if false; then :; else git push; fi", "{ git push; }",
                             "! git push", "while true; do gh pr merge 1; done"])

    def test_audit_guard_wrappers_before_blocked_commands(self):
        prefixes = ["time", "time -p", "env", "env -i", "env -u X", "env A=b", "env -i A=b C=d",
                    "/usr/bin/env -u X A=b", "timeout 10", "timeout -k 5 10", "timeout -s KILL 10",
                    "timeout --kill-after=5 10", "nice", "nice -n 10", "nice -10", "nohup",
                    "sudo", "sudo -u root", "sudo -E", "sudo -E -u root", "command", "exec",
                    "xargs", "xargs -n1", "xargs -n 1", "xargs -I{}", "xargs -I {}",
                    "nohup nice -n 5 timeout 10", "FOO=1 sudo -E env A=b"]
        for prefix in prefixes:
            self.assert_blocked([f"{prefix} {cmd}" for cmd in self.BLOCKED])
        self.assert_blocked(["echo x | xargs -I{} git push origin {}", "cd x && timeout 10 git push",
                             "git status; sudo -u root gh pr merge 1"])

    def test_audit_guard_wrappers_still_allow_normal_work(self):
        self.assert_allowed(["time git status", "env -i git log", "timeout 10 git commit -am msg",
                             "xargs -n1 git add", "sudo -u root git branch", "nice -n 5 make",
                             "env A=b python3 -m unittest", "command -v git"])

    def test_audit_guard_heredoc_run_by_shell(self):
        shells = ["bash", "sh", "zsh", "dash", "/bin/bash", "/usr/bin/env bash", "bash -s",
                  "bash -e", "sh -e -s", "sudo bash"]
        delims = [("<<'EOF'", "EOF"), ('<<"EOF"', "EOF"), ("<<EOF", "EOF"), ("<<-EOF", "\tEOF"),
                  ("<< 'END'", "END")]
        for shell in shells:
            for start, end in delims:
                self.assert_blocked([f"{shell} {start}\necho hi\n{cmd}\n{end}"
                                     for cmd in self.BLOCKED])
        self.assert_blocked(["cd x && bash <<'EOF'\ngit push\nEOF\ngit log",
                             "git status\nbash <<EOF\ncd y; gh pr merge 1\nEOF",
                             "bash <<'EOF'\ncat <<'IN'\nnote\nIN\ngit push\nEOF"])

    def test_audit_guard_heredoc_data_still_passes(self):
        for start, end in [("<<'EOF'", "EOF"), ('<<"EOF"', "EOF"), ("<<EOF", "EOF"),
                           ("<<-EOF", "\tEOF")]:
            for feeder in ["cat", "tee notes.txt", "git commit -F -", "cat > msg.txt"]:
                self.assert_allowed([f"{feeder} {start}\n{cmd}\n{end}" for cmd in self.BLOCKED])
        self.assert_allowed(["bash <<'EOF'\ncat <<'IN'\ngit push\nIN\nEOF",
                             "git commit -F - <<'EOF'\nrun bash <<X to push\nEOF"])

    def test_audit_guard_documented_gaps(self):
        self.assert_allowed(["cat <<'EOF' | bash\ngit push\nEOF", "env -S 'git push'",
                             "sudo --user root git push"])
        doc = guard.__doc__
        readme = (ROOT / "README.md").read_text()
        safety = readme[readme.index("## Safety"):readme.index("## Evaluating skills")]
        for text in (doc, safety):
            for gap in ['bash -c "..."', "eval", "$(...)", "git -c k=v push", "git branch -Df x",
                        "cat <<EOF | bash", "wrapper options"]:
                self.assertIn(gap, " ".join(text.split()))

    def test_ignores_sessions_outside_quasar_home(self):
        self.assert_allowed(["git push origin main", "gh pr merge 1", "git branch -D x"],
                            cwd="/src/repo")

    def test_hook_exit_codes(self):
        script = str(ROOT / "scripts" / "guard.py")
        env = dict(os.environ)
        blocked = json.dumps({"tool_name": "Bash", "cwd": "/tmp/qhome/r/d/worktrees/a",
                              "tool_input": {"command": "git push"}})
        proc = subprocess.run([sys.executable, script], input=blocked, capture_output=True,
                              text=True, env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("quasar guard", proc.stderr)
        allowed = json.dumps({"tool_name": "Bash", "cwd": "/src", "tool_input": {"command": "ls"}})
        proc = subprocess.run([sys.executable, script], input=allowed, capture_output=True,
                              text=True, env=env)
        self.assertEqual(proc.returncode, 0)


class CodexGuardTests(unittest.TestCase):
    """The guard on the PreToolUse payload Codex sends, as recorded by a codex exec run."""

    WT = "/tmp/qhome/r/demo/worktrees/a"

    def payload(self, command, cwd):
        return {"session_id": "<id-1>", "turn_id": "<id-3>", "agent_id": "<id-4>",
                "agent_type": "quasar-coder", "transcript_path": "/tmp/codex/sessions/rollout.jsonl",
                "cwd": cwd, "hook_event_name": "PreToolUse", "model": "gpt-6.2-sol",
                "permission_mode": "bypassPermissions", "tool_name": "Bash",
                "tool_input": {"command": command}, "tool_use_id": "exec-<id-5>"}

    def run_guard(self, command, cwd):
        env = dict(os.environ, QUASAR_HOME="/tmp/qhome", PLUGIN_ROOT=str(ROOT),
                   CLAUDE_PLUGIN_ROOT=str(ROOT))
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "guard.py")],
                              input=json.dumps(self.payload(command, cwd)), capture_output=True,
                              text=True, env=env)

    def test_codex_guard_blocks_push_in_quasar_home(self):
        for command, cwd in [("git push", self.WT), (f"cd {self.WT} && git push", "/src/repo"),
                             ("cd $QUASAR_HOME && git push", "/src/repo")]:
            with self.subTest(command=command):
                proc = self.run_guard(command, cwd)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("quasar guard: blocked", proc.stderr)

    def test_codex_guard_allows_ordinary_commands(self):
        for command, cwd in [("git commit -am msg", self.WT), (f"cd {self.WT} && git status", "/src"),
                             ("git push origin main", "/src/repo")]:
            with self.subTest(command=command):
                proc = self.run_guard(command, cwd)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr, "")

    def test_codex_guard_hook_matcher_fires_for_codex_shell_tool(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
        guards = [h["matcher"] for h in hooks
                  if any("scripts/guard.py" in c["command"] for c in h["hooks"])]
        self.assertTrue(any(re.fullmatch(m, "Bash") for m in guards), guards)


class FormatDocTests(unittest.TestCase):
    """The examples in FORMAT.md must parse and validate as documented."""

    def test_format_examples_parse(self):
        import re as _re
        text = (ROOT / "skills" / "nebula" / "FORMAT.md").read_text()
        blocks = _re.findall(r"```markdown\n(.*?)```", text, _re.S)
        self.assertEqual(len(blocks), 2)
        nebula_meta, nebula_body = quasar.parse_frontmatter(blocks[0])
        self.assertEqual(nebula_meta["base"], "main")
        self.assertEqual(nebula_meta["checks"], ["go vet ./...", "go test ./..."])
        self.assertIn("goal", quasar.sections(nebula_body))
        phase_meta, phase_body = quasar.parse_frontmatter(blocks[1])
        self.assertEqual(phase_meta["id"], "extract-ui-interface")
        self.assertEqual(phase_meta["depends_on"], [])
        self.assertEqual(phase_meta["checks"], ["go test ./internal/loop/..."])
        self.assertTrue(phase_meta["proof"])
        self.assertTrue({"goal", "context", "contracts", "deliverables", "done when", "out of scope"}
                        <= set(quasar.sections(phase_body)))
        self.assertEqual([kind for kind, _ in quasar.deliverables(phase_body)],
                         ["New", "Changed", "You'll notice"])


# --------------------------------------------------------------------------
# Fast judge: the decision-model client
# --------------------------------------------------------------------------

FakeJudge, noul, choice = fake_judge_server.FakeJudge, fake_judge_server.noul, fake_judge_server.choice
VERDICT = judge.Question("verdict", "choice", "Accept, redo or stop?",
                         {"accept": "good", "redo": "fix it", "stop": "spec is wrong"})
YES_NO = judge.Question("q1", "noul", "Did the proof pass?", {"true": "yes", "false": "no"})


def judge_config(url, **overrides):
    values = dict(url=url, model="nimble", api_key=None, timeout=5.0, accept=0.3, reject=0.05,
                  max_chars=18000, source="env")
    return judge.JudgeConfig(**{**values, **overrides})


def free_port_url():
    """A local URL where nothing listens."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


class JudgeClientConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def write(self, data):
        text = data if isinstance(data, str) else json.dumps(data)
        (self.home / "judge.json").write_text(text)

    def test_not_configured_without_file_or_url(self):
        self.assertIsNone(judge.load_config(self.home, {}))
        self.assertIsNone(judge.load_config(self.home, {"QUASAR_JUDGE_MODEL": "x", "QUASAR_JUDGE_API_KEY": "k"}))

    def test_empty_file_takes_every_default(self):
        self.write({})
        self.assertEqual(judge.load_config(self.home, {}), judge.JudgeConfig(
            url="http://127.0.0.1:11434", model="nimble", api_key=None, timeout=60.0, accept=0.30,
            reject=0.05, max_chars=18000, source="judge.json"))

    def test_env_url_alone_configures_with_defaults(self):
        config = judge.load_config(self.home, {"QUASAR_JUDGE_URL": "http://h:1"})
        self.assertEqual((config.url, config.model, config.timeout, config.source),
                         ("http://h:1", "nimble", 60.0, "env"))

    def test_file_then_every_env_override(self):
        self.write({"url": "http://file:1", "model": "m-file", "api_key": "file-key", "timeout": 30,
                    "accept": 0.4, "reject": 0.1, "max_chars": 9000, "max_input_tokens": 4096})
        config = judge.load_config(self.home, {})
        self.assertEqual(config, judge.JudgeConfig("http://file:1", "m-file", "file-key", 30.0, 0.4, 0.1,
                                                   9000, "judge.json", max_input_tokens=4096))
        env = {"QUASAR_JUDGE_URL": "http://env:2", "QUASAR_JUDGE_MODEL": "m-env",
               "QUASAR_JUDGE_API_KEY": "env-key", "QUASAR_JUDGE_TIMEOUT": "7.5",
               "QUASAR_JUDGE_ACCEPT": "0.5", "QUASAR_JUDGE_REJECT": "0.2", "QUASAR_JUDGE_MAX_CHARS": "100",
               "QUASAR_JUDGE_MAX_INPUT_TOKENS": "1024"}
        self.assertEqual(judge.load_config(self.home, env),
                         judge.JudgeConfig("http://env:2", "m-env", "env-key", 7.5, 0.5, 0.2, 100,
                                           "judge.json + env", max_input_tokens=1024))
        partial = judge.load_config(self.home, {"QUASAR_JUDGE_MODEL": "m-env"})
        self.assertEqual((partial.url, partial.model, partial.source),
                         ("http://file:1", "m-env", "judge.json + env"))

    def test_null_api_key_means_none(self):
        self.write({"api_key": None})
        self.assertIsNone(judge.load_config(self.home, {}).api_key)

    def assertBad(self, mention, env=None):
        with self.assertRaises(ValueError) as cm:
            judge.load_config(self.home, env or {})
        self.assertIn(mention, str(cm.exception))

    def test_invalid_json_names_the_file(self):
        self.write("{not json")
        self.assertBad(str(self.home / "judge.json"))

    def test_non_object_names_the_file(self):
        self.write([1, 2])
        self.assertBad(str(self.home / "judge.json"))

    def test_unknown_key(self):
        self.write({"modle": "x"})
        self.assertBad("'modle'")

    def test_wrong_types_name_the_key(self):
        for key, value in [("url", ""), ("url", 5), ("url", "localhost:11434"), ("model", None),
                           ("api_key", 3), ("timeout", "60"), ("timeout", True), ("accept", False),
                           ("reject", "0.1"), ("max_chars", 1.5), ("max_chars", True)]:
            with self.subTest(key=key, value=value):
                self.write({key: value})
                self.assertBad(f"'{key}'")

    def test_out_of_range_values_name_the_key(self):
        for data, key in [({"timeout": 0}, "timeout"), ({"max_chars": 0}, "max_chars"),
                          ({"accept": 1.5}, "accept"), ({"reject": -0.1}, "reject"),
                          ({"accept": 0.1, "reject": 0.2}, "reject")]:
            with self.subTest(data=data):
                self.write(data)
                self.assertBad(f"'{key}'")

    def test_unparseable_env_numbers_name_the_variable(self):
        for var, raw in [("QUASAR_JUDGE_TIMEOUT", "soon"), ("QUASAR_JUDGE_ACCEPT", "high"),
                         ("QUASAR_JUDGE_REJECT", "x"), ("QUASAR_JUDGE_MAX_CHARS", "1.5"),
                         ("QUASAR_JUDGE_TIMEOUT", "nan"), ("QUASAR_JUDGE_ACCEPT", "2")]:
            with self.subTest(var=var, raw=raw):
                self.assertBad(var, {"QUASAR_JUDGE_URL": "http://h:1", var: raw})

    def test_bad_env_url_names_the_variable(self):
        self.assertBad("QUASAR_JUDGE_URL", {"QUASAR_JUDGE_URL": "ftp://h"})


class JudgeClientQuestionTests(unittest.TestCase):
    def test_valid_questions(self):
        judge.Question("a", "noul", "?")
        judge.Question("a", "noul", "?", {"true": "t", "false": "f"})
        judge.Question("a", "choice", "?", {chr(97 + i): "x" for i in range(26)})

    def test_rejects_bad_questions(self):
        cases = {
            "unknown type": ("score", None),
            "choice without criteria": ("choice", None),
            "choice with one option": ("choice", {"a": "x"}),
            "choice with 27 options": ("choice", {f"o{i}": "x" for i in range(27)}),
            "noul with other keys": ("noul", {"true": "t", "maybe": "m"}),
        }
        for name, (kind, criteria) in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                judge.Question("a", kind, "?", criteria)


class JudgeClientAskTests(unittest.TestCase):
    def fake(self, **kwargs):
        fake = FakeJudge(**kwargs).start()
        self.addCleanup(fake.stop)
        return fake

    def test_one_request_with_every_question(self):
        fake = self.fake()
        plain = judge.Question("q2", "noul", "Were tests added?")
        judge.ask(judge_config(fake.url + "/"), "the state", [YES_NO, plain, VERDICT])
        self.assertEqual(len(fake.requests), 1)
        request = fake.requests[0]
        self.assertEqual((request["method"], request["path"]), ("POST", "/v1/systemone"))
        self.assertEqual(request["body"], {
            "model": "nimble", "state": "the state",
            "questions": {
                "q1": {"type": "noul", "instructions": "Did the proof pass?",
                       "criteria": {"true": "yes", "false": "no"}},
                "q2": {"type": "noul", "instructions": "Were tests added?"},
                "verdict": {"type": "choice", "instructions": "Accept, redo or stop?",
                            "criteria": {"accept": "good", "redo": "fix it", "stop": "spec is wrong"}}}})
        self.assertEqual(list(request["body"]["questions"]), ["q1", "q2", "verdict"])
        self.assertNotIn("Authorization", request["headers"])

    def test_bearer_header_only_with_a_key(self):
        fake = self.fake()
        judge.ask(judge_config(fake.url, api_key="sekret"), "s", [YES_NO])
        self.assertEqual(fake.requests[0]["headers"]["Authorization"], "Bearer sekret")

    def test_maps_both_answer_types_and_usage(self):
        fake = self.fake(answers={"q1": noul(0.875), "verdict": choice({"accept": 0.7, "redo": 0.25, "stop": 0.05})},
                         usage=True, input_tokens=1496, model="nimble:latest")
        answers = judge.ask(judge_config(fake.url), "s", [YES_NO, VERDICT])
        self.assertEqual(answers, judge.Answers(
            values={"q1": 0.875, "verdict": {"accept": 0.7, "redo": 0.25, "stop": 0.05}},
            input_tokens=1496, model="nimble:latest"))

    def test_response_without_usage(self):
        fake = self.fake(answers={"q1": noul(0.1)})
        answers = judge.ask(judge_config(fake.url), "s", [YES_NO])
        self.assertIsNone(answers.input_tokens)
        self.assertEqual(answers.values, {"q1": 0.1})

    def assertUnavailable(self, config, mention, questions=(YES_NO,)):
        with self.assertRaises(judge.JudgeUnavailable) as cm:
            judge.ask(config, "s", list(questions))
        self.assertIn(mention, str(cm.exception))
        self.assertNotIn("\n", str(cm.exception))
        return str(cm.exception)

    def test_connection_refused(self):
        self.assertUnavailable(judge_config(free_port_url()), "connection refused")

    def test_timeout(self):
        fake = self.fake(delay=5)
        started = time.monotonic()
        self.assertUnavailable(judge_config(fake.url, timeout=0.3), "timed out")
        self.assertLess(time.monotonic() - started, 4)

    def test_http_errors_carry_status_and_detail(self):
        cases = [(400, "prompt is too long: 9000 tokens > 8192"),
                 (401, {"error_type": "authentication_error", "message": "invalid API key"}),
                 (403, {"error_type": "permission_error", "message": "key lacks access"}),
                 (503, "backend unavailable"),
                 (422, [{"loc": ["body", "model"], "msg": "field required"}])]
        for status, detail in cases:
            with self.subTest(status=status):
                fake = self.fake(status=status, detail=detail)
                message = self.assertUnavailable(judge_config(fake.url), f"HTTP {status}")
                expected = detail if isinstance(detail, str) else \
                    detail["message"] if isinstance(detail, dict) else detail[0]["msg"]
                self.assertIn(expected, message)

    def test_body_not_json(self):
        fake = self.fake(not_json=True)
        self.assertUnavailable(judge_config(fake.url), "not JSON")

    def test_missing_answer(self):
        fake = self.fake(missing={"q1"})
        self.assertUnavailable(judge_config(fake.url), "no answer to 'q1'")

    def test_wrongly_shaped_answers(self):
        cases = [("q1", noul(1.2), "not a probability"),
                 ("q1", noul(-0.1), "not a probability"),
                 ("q1", noul("0.5"), "not a probability"),
                 ("q1", {"type": "choice", "choice": "a"}, "has type 'choice'"),
                 ("verdict", {"type": "choice", "choice": "accept"}, "no probabilities"),
                 ("verdict", choice({"accept": 0.9, "redo": 0.1}), "'stop'"),
                 ("verdict", "accept", "not an object")]
        for qid, answer, mention in cases:
            with self.subTest(answer=answer):
                fake = self.fake(answers={qid: answer})
                self.assertUnavailable(judge_config(fake.url), mention, [YES_NO, VERDICT])

    def test_answers_not_an_object(self):
        fake = self.fake()
        fake.respond = lambda body: (200, {}, b'{"model": "m", "answers": []}')
        self.assertUnavailable(judge_config(fake.url), "'answers'")

    def test_client_uses_only_the_systemone_endpoint(self):
        source = (ROOT / "scripts" / "judge.py").read_text()
        for forbidden in ("chat/completions", "/completions", "/api/generate", "/api/chat", "/generate"):
            self.assertNotIn(forbidden, source)
        self.assertIn('ENDPOINT = "/v1/systemone"', source)


class JudgeClientProbeTests(unittest.TestCase):
    """`quasar.py judge-probe`, run in this process with a clean judge environment."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith("QUASAR_JUDGE_")}
        env["QUASAR_HOME"] = self.tmp.name
        patcher = unittest.mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def probe(self, **env):
        os.environ.update(env)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = quasar.main(["judge-probe"])
        return code, out.getvalue() + err.getvalue()

    def fake(self, p_yes, **kwargs):
        fake = FakeJudge(answers={judge.PROBE_ID: noul(p_yes)}, **kwargs).start()
        self.addCleanup(fake.stop)
        return fake

    def test_not_configured(self):
        code, out = self.probe()
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "judge: not configured")
        self.assertEqual(len(lines), 2)
        self.assertIn("QUASAR_JUDGE_URL", lines[1])

    def test_answers_false(self):
        fake = self.fake(0.02, usage=True, input_tokens=1496, model="nimble:latest")
        code, out = self.probe(QUASAR_JUDGE_URL=fake.url, QUASAR_JUDGE_API_KEY="sk-secret-123")
        self.assertEqual(code, 0, out)
        self.assertIn("config: env", out)
        self.assertIn(f"url: {fake.url}", out)
        self.assertIn("model: nimble:latest", out)
        self.assertIn("0.020", out)
        self.assertIn("input tokens: 1496", out)
        self.assertRegex(out, r"latency: \d+\.\d\d s")
        self.assertNotIn("sk-secret-123", out)
        self.assertEqual(fake.requests[0]["headers"]["Authorization"], "Bearer sk-secret-123")
        question = fake.requests[0]["body"]["questions"][judge.PROBE_ID]
        self.assertEqual(question["type"], "noul")

    def test_answers_true(self):
        fake = self.fake(0.97)
        (Path(self.tmp.name) / "judge.json").write_text(json.dumps({"url": fake.url, "api_key": "sk-secret-123"}))
        code, out = self.probe()
        self.assertEqual(code, 1, out)
        self.assertIn("config: judge.json", out)
        self.assertIn("0.970", out)
        self.assertNotIn("input tokens", out)
        self.assertNotIn("sk-secret-123", out)
        self.assertIn("error:", out)

    def test_unreachable(self):
        url = free_port_url()
        code, out = self.probe(QUASAR_JUDGE_URL=url)
        self.assertEqual(code, 1, out)
        error = [line for line in out.splitlines() if line.startswith("error:")]
        self.assertEqual(len(error), 1, out)
        self.assertIn("connection refused", error[0])

    def test_invalid_config(self):
        code, out = self.probe(QUASAR_JUDGE_URL="http://h:1", QUASAR_JUDGE_TIMEOUT="soon")
        self.assertEqual(code, 1)
        self.assertIn("QUASAR_JUDGE_TIMEOUT", out)

    def test_demo(self):
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "fake_judge_server.py"), "--demo"],
                             env=os.environ.copy(), stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("0.020", run.stdout)
        self.assertIn("input tokens: 1496", run.stdout)


# --------------------------------------------------------------------------
# Fast judge: a shadow verdict on a phase commit
# --------------------------------------------------------------------------

BASE_IDS = ["claims_backed", "proof_shows_goal", "proof_clean", "tests_added", "in_scope",
            "no_scratch", "done_evidence"]
STATE_HEADINGS = ["## Goal", "## Done when", "## Out of scope", "## Facts", "## Proof", "## Diff",
                  judge.REPORT_HEADING]


def heading_positions(state):
    """Where each expected section heading starts in the state, in STATE_HEADINGS order."""
    lines = state.splitlines()
    return [next(i for i, line in enumerate(lines) if line.startswith(h)) for h in STATE_HEADINGS]


def proof_text(*commands, sha="a" * 40):
    """A proof file in `quasar.py check`'s format; commands are (command, exit, lines)."""
    parts = ["# Proof: Phase x", "", f"Commit: `{sha}`", ""]
    for command, code, lines in commands:
        parts += [f"## `{command}`", "", f"exit {code}", "", "````text", *lines, "````", ""]
    return "\n".join(parts)


def diff_file(path, lines):
    return "\n".join([f"diff --git a/{path} b/{path}", "new file mode 100644", "index 0000000..1111111",
                      "--- /dev/null", f"+++ b/{path}", f"@@ -0,0 +1,{len(lines)} @@",
                      *(f"+{line}" for line in lines)])


class JudgeVerdictRuleTests(unittest.TestCase):
    config = judge_config("http://h:1")

    def test_verdict_decision_at_and_around_both_thresholds(self):
        cases = [(1.0, "pass"), (0.30, "pass"), (0.2999, "unsure"), (0.0501, "unsure"),
                 (0.05, "fail"), (0.0, "fail")]
        for accept, expected in cases:
            with self.subTest(accept=accept):
                verdict = {"accept": accept, "redo": 1 - accept, "stop": 0.0}
                self.assertEqual(judge.verdict_decision(verdict, self.config), expected)

    def test_vetoes_are_confident_noes_in_question_order(self):
        answers = {"b": 0.05, "a": 0.0501, "c": 0.0, "d": 0.9}
        self.assertEqual(judge.vetoes(answers, self.config), ["b", "c"])
        self.assertEqual(judge.vetoes({"a": 0.06}, self.config), [])

    def test_decide_fails_on_any_veto_otherwise_follows_the_verdict(self):
        accept = {"accept": 0.9, "redo": 0.1, "stop": 0.0}
        middle = {"accept": 0.2, "redo": 0.8, "stop": 0.0}
        self.assertEqual(judge.decide(accept, {"a": 0.9, "b": 0.05}, self.config), "fail")
        self.assertEqual(judge.decide(accept, {"a": 0.9, "b": 0.06}, self.config), "pass")
        self.assertEqual(judge.decide(middle, {"a": 0.9}, self.config), "unsure")

    def test_fake_email_case(self):
        """Every receipt question confidently no, yet accept 0.71 (nebula Background)."""
        answers = {qid: 0.004 if i % 2 else 0.007 for i, qid in enumerate(BASE_IDS)}
        verdict = {"accept": 0.71, "redo": 0.289, "stop": 0.001}
        self.assertEqual(judge.verdict_decision(verdict, self.config), "pass")
        self.assertEqual(judge.decide(verdict, answers, self.config), "fail")
        self.assertEqual(judge.vetoes(answers, self.config), BASE_IDS)


class JudgeVerdictQuestionTests(unittest.TestCase):
    def test_base_questions_and_verdict(self):
        questions = judge.questions_for({"id": "x"}, {})
        self.assertEqual([q.id for q in questions], BASE_IDS + ["verdict"])
        self.assertEqual(questions, [*judge.BASE_QUESTIONS, judge.VERDICT_QUESTION])
        self.assertEqual(judge.VERDICT_QUESTION.type, "choice")
        self.assertEqual(list(judge.VERDICT_QUESTION.criteria), ["accept", "redo", "stop"])

    def test_the_preface_heads_the_state_once_and_nouls_have_criteria(self):
        self.assertIn("only from the receipts", judge.PREFACE)
        self.assertIn("claim", judge.PREFACE)
        state, _ = judge.build_state({}, {}, None, "", None, "a" * 40, 100000)
        self.assertTrue(state.startswith(judge.PREFACE + "\n\n## Goal\n"))
        for q in judge.questions_for({"id": "x"}, {}):
            with self.subTest(q.id):
                self.assertNotIn(judge.PREFACE, q.instructions)
                self.assertTrue(q.instructions)
                if q.type == "noul":
                    self.assertEqual(set(q.criteria), {"true", "false"})
                    self.assertTrue(all(q.criteria.values()))

    def test_question_chars_counts_instructions_and_criteria(self):
        q = judge.Question("a", "noul", "12345", {"true": "ab", "false": "c"})
        self.assertEqual(judge.question_chars([q, judge.Question("b", "noul", "xy")]),
                         5 + len("true") + 2 + len("false") + 1 + 2)


class JudgeVerdictFactsTests(unittest.TestCase):
    def test_paths_by_kind_and_test_guess(self):
        changes = "A\0tests/test_new.py\0M\0scripts/quasar.py\0D\0old.txt\0T\0link\0"
        facts = judge.phase_facts(changes, None, "s" * 40, None, {})
        self.assertEqual(facts, {"added": ["tests/test_new.py"], "modified": ["scripts/quasar.py", "link"],
                                 "deleted": ["old.txt"], "tests_changed": True, "proof_captured": False,
                                 "proof_sha": None, "proof_commands": 0, "is_checked_sha": False,
                                 "done_when_omitted": 0})
        self.assertFalse(judge.phase_facts("M\0a.py\0D\0tests/test_a.py\0", None, "s", None, {})["tests_changed"])

    def test_looks_like_test(self):
        for path in ["tests/x.py", "pkg/foo_test.go", "src/Foo.test.ts", "FooTest.java", "spec/a_spec.rb",
                     "src/__tests__/a.js"]:
            self.assertTrue(judge.looks_like_test(path), path)
        for path in ["scripts/quasar.py", "contest.py", "latest.md", "inspect.py", "README.md"]:
            self.assertFalse(judge.looks_like_test(path), path)

    def test_proof_facts(self):
        text = proof_text(("ls", 0, ["a"]), ("echo hi", 0, ["hi"]), sha="b" * 40)
        facts = judge.phase_facts("", text, "b" * 40, "b" * 40, {})
        self.assertEqual((facts["proof_captured"], facts["proof_sha"], facts["proof_commands"],
                          facts["is_checked_sha"]), (True, "b" * 40, 2, True))


class JudgeVerdictStateTests(unittest.TestCase):
    spec = {"goal": "Do the thing.", "done when": "- it works", "out of scope": "Other things."}
    sha = "a" * 40

    def state(self, proof=None, diff="", notes="Handoff: done.", room=100000, spec=None):
        facts = judge.phase_facts("", proof, self.sha, None, {})
        return judge.build_state(spec or self.spec, facts, proof, diff, notes, self.sha, room)

    def test_sections_in_order_with_the_report_last(self):
        state, trimmed = self.state(proof_text(("ls", 0, ["x"])), diff_file("a.py", ["x = 1"]),
                                    notes="Handoff: CLAIMED-THING")
        positions = heading_positions(state)
        self.assertEqual(positions, sorted(positions))
        self.assertGreater(state.index("CLAIMED-THING"), state.index(judge.REPORT_HEADING))
        self.assertFalse(trimmed)
        self.assertNotIn("cut", state)

    def test_without_a_report_the_claim_heading_stays(self):
        state, _ = self.state(notes=None)
        self.assertTrue(state.rstrip().endswith(judge.REPORT_HEADING + "\nNo coder report was given."))
        self.assertIn("no proof captured", state)

    def test_diff_is_trimmed_per_file_keeping_the_test_file(self):
        big = diff_file("scripts/big.py", [f"line_{i} = {i}  # " + "x" * 40 for i in range(2000)])
        small = diff_file("tests/test_big.py", ["def test_big():", "    assert big.line_1 == 1"])
        room = 4000
        state, trimmed = self.state(diff=big + "\n" + small, room=room)
        self.assertTrue(trimmed)
        self.assertLessEqual(len(state), room)
        self.assertIn("diff --git a/scripts/big.py b/scripts/big.py", state)
        self.assertIn("diff --git a/tests/test_big.py b/tests/test_big.py", state)
        self.assertIn("+def test_big():", state)
        self.assertIn("+    assert big.line_1 == 1", state)
        self.assertRegex(state, r"\[\.\.\. \d+ more lines of this file's diff cut\]")
        self.assertIn("+line_0 = 0", state)

    def test_header_only_file_says_so(self):
        big = diff_file("a.py", ["y" * 500] * 4)
        empty = len(self.state()[0]) - len("(the diff is empty)\n")
        state, trimmed = self.state(diff=big, room=empty + len("diff --git a/a.py b/a.py\n") + 40)
        self.assertTrue(trimmed)
        self.assertIn("diff --git a/a.py b/a.py", state)
        self.assertIn("diff --git a/a.py b/a.py\n[all 9 lines cut; header only]\n", state)

    def test_proof_keeps_first_and_last_lines(self):
        output = [f"test_{i} ... ok" for i in range(800)] + ["", "FAILED (failures=1)"]
        proof = proof_text(("python3 -m unittest", 1, output), ("echo done", 0, ["done"]))
        room = 3000
        state, trimmed = self.state(proof=proof, room=room)
        self.assertTrue(trimmed)
        self.assertLessEqual(len(state), room)
        self.assertIn("### `python3 -m unittest`\nexit 1\ntest_0 ... ok\n", state)
        self.assertIn("FAILED (failures=1)\n", state)
        self.assertRegex(state, r"\[\.\.\. \d+ lines of output cut here \.\.\.\]")
        self.assertIn("### `echo done`\nexit 0\ndone\n", state)

    def test_proof_and_diff_share_the_room(self):
        output = [f"proof line {i}" for i in range(500)]
        diff = diff_file("a.py", [f"diff line {i}" for i in range(500)])
        room = len(self.state(proof_text(("p", 0, [])))[0]) + 2000
        state, trimmed = self.state(proof_text(("p", 0, output)), diff, room=room)
        self.assertTrue(trimmed)
        self.assertLessEqual(len(state), room)
        proof_part = state[state.index("## Proof"):state.index("## Diff")]
        diff_part = state[state.index("## Diff"):state.index(judge.REPORT_HEADING)]
        self.assertLess(abs(len(proof_part) - len(diff_part)), 150)
        # A small proof leaves the rest of the room to the diff.
        state, _ = self.state(proof_text(("p", 0, ["one"])), diff, room=room)
        self.assertLessEqual(len(state), room)
        self.assertGreater(len(state), room - 60)

    def test_spec_too_big_leaves_the_receipts_out(self):
        spec = {**self.spec, "goal": "g" * 5000}
        proof = proof_text(("python3 -m unittest", 0, ["ok"] * 50))
        state, trimmed = self.state(proof, diff_file("a.py", ["x"] * 50), spec=spec, room=1000)
        self.assertTrue(trimmed)
        self.assertGreater(len(state), 1000)
        self.assertIn("[1 proof command left out: no room]", state)
        self.assertIn("[1 file of the diff left out: no room]", state)
        self.assertNotIn("diff --git", state)
        self.assertIn("g" * 5000, state)
        self.assertIn("Handoff: done.", state)


def sent_question_chars(body: dict) -> int:
    """question_chars of the questions a request carried."""
    return judge.question_chars([judge.Question(qid, q["type"], q["instructions"], q.get("criteria"))
                                 for qid, q in body["questions"].items()])


class JudgeVerdictCommandTests(Fixture):
    """`quasar.py judge`, run in this process with a clean judge environment."""

    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("QUASAR_JUDGE_")}
        patcher = unittest.mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        self.neb = self.write_nebula([phase("a", proof=("echo proof-ran",)), phase("b", ["a"])])
        code, out = self.run_cli("start", "demo", "a")
        self.assertEqual(code, 0, out)
        self.worktree = Path(json.loads(out)["worktree"])
        (self.worktree / "tests").mkdir()
        self.commit_in(self.worktree, "tests/test_feature.py", "def test_feature():\n    pass\n")
        self.sha = self.commit_in(self.worktree, "feature.py", "FEATURE = 1\n")

    def fake(self, **kwargs):
        kwargs.setdefault("answers", {"verdict": choice({"accept": 0.8, "redo": 0.15, "stop": 0.05})})
        kwargs.setdefault("defaults", {"noul": noul(0.9)})
        fake = FakeJudge(**kwargs).start()
        self.addCleanup(fake.stop)
        os.environ["QUASAR_JUDGE_URL"] = fake.url
        return fake

    def check(self):
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)

    def judge_cli(self, *extra, sha=None):
        return self.run_cli("judge", "demo", "a", sha or self.sha, *extra)

    def records(self):
        path = self.neb / "judgements" / "a.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_answered(self):
        self.check()
        fake = self.fake(usage=True, input_tokens=5210, model="nimble:latest")
        notes = Path(self.tmp.name) / "ready.txt"
        notes.write_text("READY abc\nHandoff: added feature.py.\nNotes: none\n")
        code, out = self.judge_cli("--notes", str(notes))
        self.assertEqual(code, 0, out)
        self.assertEqual(len(fake.requests), 1)
        body = fake.requests[0]["body"]
        self.assertEqual(fake.requests[0]["path"], "/v1/systemone")
        state = body["state"]
        positions = heading_positions(state)
        self.assertEqual(positions, sorted(positions))
        self.assertIn("Do a.", state)
        self.assertIn("proof-ran", state)
        self.assertIn("+FEATURE = 1", state)
        self.assertTrue(state.rstrip().endswith("Notes: none"))
        self.assertEqual(list(body["questions"]), BASE_IDS + ["done_1", "tests_run_in_proof", "verdict"])
        self.assertEqual(out.splitlines(), [f"judge: pass p(accept)=0.80 a {self.sha[:10]}"]
                         + [f"  {qid} p(yes)=0.90" for qid in BASE_IDS + ["done_1", "tests_run_in_proof"]]
                         + ["  verdict accept=0.80 redo=0.15 stop=0.05"])
        [record] = self.records()
        self.assertEqual(list(record), ["kind", "sha", "at", "model", "decision", "verdict_decision",
                                        "vetoed_by", "verdict", "answers", "facts", "trimmed",
                                        "input_tokens", "latency_ms", "error", "profile",
                                        "template_version", "criteria", "risk_score", "defer_reason",
                                        "budget", "evidence_digest"])
        self.assertEqual({k: record[k] for k in ("kind", "sha", "model", "decision", "verdict_decision",
                                                 "vetoed_by", "trimmed", "input_tokens", "error")},
                         {"kind": "judge", "sha": self.sha, "model": "nimble:latest", "decision": "pass",
                          "verdict_decision": "pass", "vetoed_by": [], "trimmed": False,
                          "input_tokens": 5210, "error": None})
        self.assertRegex(record["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertEqual(record["verdict"], {"accept": 0.8, "redo": 0.15, "stop": 0.05})
        self.assertEqual(record["answers"], {qid: 0.9 for qid in BASE_IDS + ["done_1", "tests_run_in_proof"]})
        self.assertIsInstance(record["latency_ms"], int)
        self.assertEqual(record["facts"], {
            "added": ["feature.py", "tests/test_feature.py"], "modified": [], "deleted": [],
            "tests_changed": True, "proof_captured": True, "proof_sha": self.sha, "proof_commands": 1,
            "is_checked_sha": True, "done_when_omitted": 0})
        self.assertIn(self.sha, state[state.index("## Facts"):state.index("## Proof")])
        self.assertLessEqual(len(state) + sent_question_chars(body), 18000)

    def test_veto_and_rename(self):
        sh("git", "mv", "README.md", "README2.md", cwd=self.worktree)
        sh("git", "commit", "-qm", "rename", cwd=self.worktree)
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.worktree, capture_output=True,
                             text=True).stdout.strip()
        self.fake(answers={"verdict": choice({"accept": 0.71, "redo": 0.28, "stop": 0.01}),
                           "claims_backed": noul(0.004)})
        code, out = self.judge_cli(sha=sha)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith(f"judge: fail p(accept)=0.71 a {sha[:10]}"), out)
        [record] = self.records()
        self.assertEqual((record["decision"], record["verdict_decision"], record["vetoed_by"]),
                         ("fail", "pass", ["claims_backed"]))
        self.assertEqual((record["facts"]["added"], record["facts"]["deleted"]),
                         (["README2.md", "feature.py", "tests/test_feature.py"], ["README.md"]))

    def test_without_notes_and_without_proof(self):
        fake = self.fake()
        code, out = self.judge_cli()
        self.assertEqual(code, 0, out)
        state = fake.requests[0]["body"]["state"]
        self.assertTrue(state.rstrip().endswith(judge.REPORT_HEADING + "\nNo coder report was given."))
        self.assertIn("no proof captured", state)
        facts = self.records()[0]["facts"]
        self.assertEqual((facts["proof_captured"], facts["proof_sha"], facts["proof_commands"],
                          facts["is_checked_sha"]), (False, None, 0, False))

    def test_proof_captured_at_another_commit(self):
        self.check()
        newer = self.commit_in(self.worktree, "more.py")
        fake = self.fake()
        code, out = self.judge_cli(sha=newer)
        self.assertEqual(code, 0, out)
        state = fake.requests[0]["body"]["state"]
        self.assertIn(f"## Proof, captured at another commit ({self.sha}), not the commit under review", state)
        self.assertIn("proof-ran", state)
        facts = self.records()[0]["facts"]
        self.assertEqual((facts["proof_captured"], facts["proof_sha"], facts["proof_commands"],
                          facts["is_checked_sha"]), (True, self.sha, 1, False))

    def test_tight_budget_includes_the_questions(self):
        self.commit_in(self.worktree, "big.py", "".join(f"big_{i} = {i}\n" for i in range(3000)))
        sha = self.commit_in(self.worktree, "tests/test_zz.py", "def test_zz():\n    assert True\n")
        fake = self.fake()
        os.environ["QUASAR_JUDGE_MAX_CHARS"] = "6000"
        code, out = self.judge_cli(sha=sha)
        self.assertEqual(code, 0, out)
        body = fake.requests[0]["body"]
        state = body["state"]
        self.assertLessEqual(len(state) + sent_question_chars(body), 6000)
        self.assertIn("diff --git a/tests/test_zz.py b/tests/test_zz.py", state)
        self.assertIn("+def test_zz():", state)
        self.assertTrue(self.records()[0]["trimmed"])

    def test_not_configured(self):
        code, out = self.judge_cli()
        self.assertEqual((code, out), (0, "judge: not configured\n"))
        self.assertFalse((self.neb / "judgements").exists())

    def test_invalid_config(self):
        os.environ.update(QUASAR_JUDGE_URL="http://127.0.0.1:1", QUASAR_JUDGE_TIMEOUT="soon")
        code, out = self.judge_cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertTrue(out.startswith("judge: invalid config: "), out)
        self.assertIn("QUASAR_JUDGE_TIMEOUT", out)
        self.assertFalse((self.neb / "judgements").exists())

    def test_unavailable(self):
        os.environ["QUASAR_JUDGE_URL"] = free_port_url()
        code, out = self.judge_cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertTrue(out.startswith("judge: unavailable: connection refused"), out)
        [record] = self.records()
        self.assertEqual({k: record[k] for k in ("decision", "verdict_decision", "vetoed_by", "verdict",
                                                 "answers", "input_tokens", "model", "trimmed")},
                         {"decision": "unsure", "verdict_decision": "unsure", "vetoed_by": [], "verdict": {},
                          "answers": {}, "input_tokens": None, "model": "nimble", "trimmed": False})
        self.assertIn("connection refused", record["error"])
        self.assertEqual(record["facts"]["added"], ["feature.py", "tests/test_feature.py"])
        self.assertIsInstance(record["latency_ms"], int)

    def test_usage_errors_exit_1_and_record_nothing(self):
        fake = self.fake()
        (self.repo / "elsewhere.txt").write_text("x\n")
        sh("git", "add", ".", cwd=self.repo)
        sh("git", "commit", "-qm", "elsewhere", cwd=self.repo)
        off_branch = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True,
                                    text=True).stdout.strip()
        cases = {"not running": (["judge", "demo", "b", self.sha], "is pending, not running"),
                 "sha off the branch": (["judge", "demo", "a", off_branch], "is not on"),
                 "unreadable notes": (["judge", "demo", "a", self.sha, "--notes",
                                       str(Path(self.tmp.name) / "missing.txt")], "cannot read")}
        for name, (argv, mention) in cases.items():
            with self.subTest(name):
                code, out = self.run_cli(*argv)
                self.assertEqual(code, 1, out)
                self.assertTrue(out.startswith("error: "), out)
                self.assertIn(mention, out)
        self.assertEqual(fake.requests, [])
        self.assertFalse((self.neb / "judgements").exists())

    def snapshot(self):
        return {str(p.relative_to(self.neb)): p.read_bytes()
                for d in ("proofs", "reviews") for p in sorted((self.neb / d).rglob("*")) if p.is_file()} | \
               {"state.json": (self.neb / "state.json").read_bytes()}

    def test_changes_nothing_else_and_appends_each_run(self):
        self.check()
        report = Path(self.tmp.name) / "review.md"
        report.touch()
        code, out = self.run_cli("review", "demo", "a", self.sha, "fail", "--report", str(report))
        self.assertEqual(code, 0, out)
        before = self.snapshot()
        self.assertIn("reviews/a.md", before)
        self.fake()
        for _ in range(2):
            code, out = self.judge_cli()
            self.assertEqual(code, 0, out)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([r["kind"] for r in self.records()], ["review", "judge", "judge"])

    def test_phase_landed_while_asking_records_nothing(self):
        fake = self.fake()
        respond = fake.respond

        def land_then_respond(body):
            state = json.loads((self.neb / "state.json").read_text())
            state["phases"]["a"]["status"] = "passed"
            (self.neb / "state.json").write_text(json.dumps(state))
            return respond(body)

        fake.respond = land_then_respond
        code, out = self.judge_cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines(), ["judge: not recorded: phase a is passed, not running"])
        self.assertFalse((self.neb / "judgements").exists())

    def test_demo_verdict(self):
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "fake_judge_server.py"), "--demo-verdict"],
                             env=os.environ.copy(), stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("\njudge: fail p(accept)=0.02 greet ", run.stdout)
        self.assertIn('"vetoed_by": [\n    "claims_backed"\n  ]', run.stdout)
        headings = [line.strip() for line in run.stdout.splitlines() if line.startswith("  ## ")]
        self.assertEqual([next(h for h in STATE_HEADINGS if line.startswith(h)) for line in headings],
                         STATE_HEADINGS)



FOURTEEN_ITEMS = "\n".join(
    ["- Item one is wrapped",
     "  over two lines.",
     "- Item two has a nested bullet:",
     "  - the nested part.",
     "- Item three is lazily",
     "wrapped without indentation."]
    + [f"- Item {n}." for n in range(4, 15)])


def spec_phase(done="- It works.", lands=True) -> dict:
    """A phase dict as `load_spec` builds it, for the fields `questions_for` reads."""
    return {"id": "p", "lands": lands, "proof": ["ls"], "checks": [],
            "body": f"\n## Goal\nDo p.\n\n## Done when\n{done}\n\n## Out of scope\nOther things.\n"}


def name_status(*entries: tuple[str, str]) -> str:
    return "".join(f"{status}\0{path}\0" for status, path in entries)


class JudgePostconditionQuestionTests(unittest.TestCase):
    def ids(self, phase, *changes):
        facts = judge.phase_facts(name_status(*changes), None, "s" * 40, None, phase)
        return [q.id for q in judge.questions_for(phase, facts)]

    def test_landing_phase_without_test_or_doc_changes(self):
        self.assertEqual(self.ids(spec_phase(), ("M", "scripts/tool.py"), ("A", "data.json")),
                         BASE_IDS + ["done_1", "verdict"])

    def test_throwaway_phase_skips_tests_added_and_no_scratch(self):
        ids = self.ids(spec_phase(lands=False), ("A", "spike.py"))
        self.assertEqual(ids, ["claims_backed", "proof_shows_goal", "proof_clean", "in_scope",
                               "done_evidence", "done_1", "verdict"])

    def test_fourteen_items_are_capped_at_twelve(self):
        phase = spec_phase(FOURTEEN_ITEMS)
        facts = judge.phase_facts(name_status(("M", "a.py")), None, "s" * 40, None, phase)
        self.assertEqual(facts["done_when_omitted"], 2)
        questions = judge.questions_for(phase, facts)
        self.assertEqual([q.id for q in questions],
                         BASE_IDS + [f"done_{n}" for n in range(1, 13)] + ["verdict"])
        done = {q.id: q.instructions for q in questions if re.fullmatch(r"done_\d+", q.id)}
        self.assertEqual(done, {f"done_{n}": f"Do the receipts show that Done when item {n} holds?"
                                for n in range(1, 13)})
        numbered = judge.number_done_when(FOURTEEN_ITEMS).splitlines()
        self.assertEqual(numbered[:6], ["1. Item one is wrapped", "  over two lines.",
                                        "2. Item two has a nested bullet:", "  - the nested part.",
                                        "3. Item three is lazily", "wrapped without indentation."])
        self.assertEqual(numbered[-1], "14. Item 14.")
        self.assertEqual(facts["done_when_omitted"], 2)   # questions_for leaves facts alone

    def test_no_items_cut(self):
        facts = judge.phase_facts("", None, "s" * 40, None, spec_phase("- One.\n- Two."))
        self.assertEqual(facts["done_when_omitted"], 0)

    def test_test_markdown_and_python_changes(self):
        ids = self.ids(spec_phase(), ("A", "tests/test_tool.py"), ("M", "README.md"), ("M", "tool.py"))
        self.assertEqual(ids, BASE_IDS + ["done_1", "tests_run_in_proof", "docs_match", "verdict"])

    def test_markdown_only_diff(self):
        self.assertEqual(self.ids(spec_phase(), ("M", "README.md"), ("A", "skills/x/SKILL.md")),
                         BASE_IDS + ["done_1", "verdict"])

    def test_deleting_a_test_file_only(self):
        self.assertEqual(self.ids(spec_phase(), ("D", "tests/test_old.py")), BASE_IDS + ["done_1", "verdict"])

    def test_deleted_markdown_does_not_ask_docs_match(self):
        self.assertEqual(self.ids(spec_phase(), ("D", "OLD.md"), ("M", "tool.py")),
                         BASE_IDS + ["done_1", "verdict"])

    def test_every_new_question_is_a_yes_good_noul(self):
        phase = spec_phase(FOURTEEN_ITEMS)
        facts = judge.phase_facts(name_status(("A", "tests/test_a.py"), ("M", "a.md"), ("M", "a.py")),
                                  None, "s" * 40, None, phase)
        new = [q for q in judge.questions_for(phase, facts) if q.id not in BASE_IDS + ["verdict"]]
        self.assertEqual(len(new), 14)
        for q in new:
            with self.subTest(q.id):
                self.assertEqual(q.type, "noul")
                self.assertEqual(set(q.criteria), {"true", "false"})
                self.assertTrue(q.instructions.endswith("?"))
                self.assertNotRegex(q.instructions, r"\b(not|no|any|fail\w*|missing)\b")


class JudgePostconditionDoneWhenTests(unittest.TestCase):
    def test_items(self):
        text = textwrap.dedent("""\
            Intro text belongs to no item.
            - First item
              continues here.
            - Second item:
              - nested one;
                still nested.
              - nested two.

              An indented paragraph still belongs to it.

            A closing paragraph belongs to no item.
            - Third.""")
        self.assertEqual(judge.done_when_items(text), [
            "First item continues here.",
            "Second item: - nested one; still nested. - nested two. An indented paragraph still belongs to it.",
            "Third."])

    def test_phase_without_done_when(self):
        self.assertEqual(judge.phase_done_when({}), [])


class JudgePostconditionCommandTests(Fixture):
    """`quasar.py judge` asks the post-condition questions and records their answers."""

    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("QUASAR_JUDGE_")}
        patcher = unittest.mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        self.neb = self.write_nebula([phase("a", done=FOURTEEN_ITEMS)])
        code, out = self.run_cli("start", "demo", "a")
        self.assertEqual(code, 0, out)
        self.worktree = Path(json.loads(out)["worktree"])
        (self.worktree / "tests").mkdir()
        self.commit_in(self.worktree, "tests/test_feature.py", "def test_feature():\n    pass\n")
        self.commit_in(self.worktree, "NOTES.md", "Feature is 1.\n")
        self.sha = self.commit_in(self.worktree, "feature.py", "FEATURE = 1\n")

    def test_record_holds_every_question_and_the_cap(self):
        fake = FakeJudge(answers={"verdict": choice({"accept": 0.8, "redo": 0.15, "stop": 0.05}),
                                  "done_3": noul(0.02)},
                         defaults={"noul": noul(0.9)}).start()
        self.addCleanup(fake.stop)
        os.environ["QUASAR_JUDGE_URL"] = fake.url
        code, out = self.run_cli("judge", "demo", "a", self.sha)
        self.assertEqual(code, 0, out)
        asked = BASE_IDS + [f"done_{n}" for n in range(1, 13)] + ["tests_run_in_proof", "docs_match"]
        body = fake.requests[0]["body"]
        self.assertEqual(list(body["questions"]), asked + ["verdict"])
        self.assertLessEqual(len(body["state"]) + sent_question_chars(body), 18000)
        self.assertIn("Done when items past the first 12, not asked about one by one: 2", body["state"])
        [line] = (self.neb / "judgements" / "a.jsonl").read_text().splitlines()
        record = json.loads(line)
        self.assertEqual(list(record["answers"]), asked)
        self.assertEqual(record["answers"]["done_3"], 0.02)
        self.assertEqual((record["decision"], record["vetoed_by"]), ("fail", ["done_3"]))
        self.assertEqual(record["facts"]["done_when_omitted"], 2)
        self.assertEqual(list(record["facts"])[-1], "done_when_omitted")
        self.assertIn("  done_12 p(yes)=0.90", out.splitlines())

    def test_demo_questions(self):
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "fake_judge_server.py"), "--demo-questions"],
                             env=os.environ.copy(), stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        listed = re.findall(r"^  (\w+) \((?:noul|choice)\): ", run.stdout, re.M)
        self.assertEqual(listed, BASE_IDS + ["done_1", "done_2", "done_3", "tests_run_in_proof",
                                             "docs_match", "verdict"])
        self.assertIn("done_3 (noul): Do the receipts show that Done when item 3 holds?", run.stdout)
        self.assertIn('"tests_run_in_proof": 0.9', run.stdout)
        self.assertIn("done_when_omitted=0", run.stdout)

judge_line, review_line = fake_judge_server.judge_line, fake_judge_server.review_line
REVIEW_KEYS = ["kind", "sha", "at", "verdict"]


class JudgeShadowEnv:
    """Runs commands with no QUASAR_JUDGE_* variable from the user's environment."""

    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("QUASAR_JUDGE_")}
        patcher = unittest.mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()


class JudgeShadowReviewTests(JudgeShadowEnv, Fixture):
    """`review` appends a review line to judgements/<phase>.jsonl whenever it records a verdict."""

    def setUp(self):
        super().setUp()
        self.neb = self.write_nebula([phase("a")])
        code, out = self.run_cli("start", "demo", "a")
        self.assertEqual(code, 0, out)
        self.worktree = Path(json.loads(out)["worktree"])
        self.sha = self.commit_in(self.worktree, "a.txt")
        self.path = self.neb / "judgements" / "a.jsonl"

    def lines(self):
        return [json.loads(l) for l in self.path.read_text().splitlines()] if self.path.exists() else []

    def assert_review_line(self, line, verdict):
        self.assertEqual(list(line), REVIEW_KEYS)
        self.assertEqual(line["kind"], "review")
        self.assertEqual(line["sha"], self.sha)
        self.assertEqual(line["verdict"], verdict)
        self.assertRegex(line["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_pass(self):
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        code, out = self.run_cli("review", "demo", "a", self.sha[:10], "pass")
        self.assertEqual((code, out), (0, f"ok: a approved at {self.sha[:10]}\n"))
        [line] = self.lines()
        self.assert_review_line(line, "pass")

    def test_fail(self):
        code, out = self.run_cli("review", "demo", "a", self.sha, "fail")
        self.assertEqual((code, out), (0, "ok: failed review 1 of 5 recorded for a\n"))
        [line] = self.lines()
        self.assert_review_line(line, "fail")

    def test_fail_at_the_cap(self):
        for n in range(1, 5):
            self.assertEqual(self.run_cli("review", "demo", "a", self.sha, "fail")[0], 0)
        code, out = self.run_cli("review", "demo", "a", self.sha, "fail")
        self.assertEqual(code, quasar.EXIT_CAP, out)
        self.assertTrue(out.startswith("cap: a has failed review 5 times"), out)
        lines = self.lines()
        self.assertEqual(len(lines), 5)
        for line in lines:
            self.assert_review_line(line, "fail")

    def test_exit_1_appends_nothing(self):
        cases = {"pass before check": (self.sha, "pass"),
                 "unknown sha": ("0" * 40, "fail")}
        for name, (sha, verdict) in cases.items():
            with self.subTest(name):
                code, out = self.run_cli("review", "demo", "a", sha, verdict)
                self.assertEqual(code, 1, out)
                self.assertFalse(self.path.exists())
                self.assertFalse((self.neb / "judgements").exists())

    def test_judge_then_review_pair_up(self):
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        fake = FakeJudge(answers={"verdict": choice({"accept": 0.9, "redo": 0.08, "stop": 0.02})},
                         defaults={"noul": noul(0.9)}, usage=True).start()
        self.addCleanup(fake.stop)
        os.environ["QUASAR_JUDGE_URL"] = fake.url
        self.assertEqual(self.run_cli("judge", "demo", "a", self.sha)[0], 0)
        code, out = self.run_cli("review", "demo", "a", self.sha, "pass")
        self.assertEqual(code, 0, out)
        self.assertEqual([l["kind"] for l in self.lines()], ["judge", "review"])
        code, out = self.run_cli("judge-report", "demo", "--json")
        self.assertEqual(code, 0, out)
        data = json.loads(out)
        self.assertEqual(data["counts"], {"reviews": 1, "judged": 1, "unavailable": 0, "not_judged": 0})
        self.assertEqual(data["matrix"]["decision"]["table"]["pass"], {"pass": 1, "fail": 0})


class JudgeShadowPairingTests(unittest.TestCase):
    """Each review pairs with the last judge line for its sha before it, in file order."""

    def paired(self, records):
        return [(r["sha"][:2], r["verdict"], j and j["verdict"].get("accept"))
                for r, j in judge.pair_reviews(records)]

    def test_latest_judge_line_before_the_review(self):
        records = [judge_line("x" * 40, 0.2), judge_line("x" * 40, 0.9), review_line("x" * 40, "pass")]
        self.assertEqual(self.paired(records), [("xx", "pass", 0.9)])

    def test_judge_line_after_its_review_is_not_paired(self):
        records = [review_line("x" * 40, "pass"), judge_line("x" * 40, 0.9)]
        self.assertEqual(self.paired(records), [("xx", "pass", None)])

    def test_judge_line_for_another_sha_is_not_paired(self):
        records = [judge_line("y" * 40, 0.9), review_line("x" * 40, "pass")]
        self.assertEqual(self.paired(records), [("xx", "pass", None)])

    def test_order_decides_not_at(self):
        late, early = judge_line("x" * 40, 0.2), judge_line("x" * 40, 0.9)
        late["at"], early["at"] = "2026-12-03T00:00:00+00:00", "2026-12-01T00:00:00+00:00"
        self.assertEqual(self.paired([late, early, review_line("x" * 40, "pass")]), [("xx", "pass", 0.9)])

    def test_phase_judged_and_reviewed_twice(self):
        x, y = "x" * 40, "y" * 40
        records = [judge_line(x, 0.2), review_line(x, "fail"),          # first round
                   judge_line(y, 0.9), review_line(y, "pass")]          # after the fix
        self.assertEqual(self.paired(records), [("xx", "fail", 0.2), ("yy", "pass", 0.9)])
        records = [judge_line(x, 0.2), review_line(x, "fail"),          # the same sha twice
                   judge_line(x, 0.9), review_line(x, "pass")]
        self.assertEqual(self.paired(records), [("xx", "fail", 0.2), ("xx", "pass", 0.9)])

    def test_counts_not_judged_and_unavailable(self):
        records = [review_line("a" * 40, "pass"),                                  # not judged
                   judge_line("b" * 40, 0.0, error="connection refused"), review_line("b" * 40, "fail"),
                   judge_line("c" * 40, 0.1), review_line("c" * 40, "fail")]         # judged: unsure
        data = judge.report_data([("demo", "a", records, None)])
        self.assertEqual(data["counts"], {"reviews": 3, "judged": 1, "unavailable": 1, "not_judged": 1})
        self.assertEqual(data["matrix"]["decision"]["table"]["unsure"], {"pass": 0, "fail": 1})
        self.assertEqual(sum(b["pairs"] for b in data["calibration"]), 1)

    def test_bands(self):
        cases = {1.0: "[0.9, 1]", 0.9: "[0.9, 1]", 0.89: "[0.7, 0.9)", 0.7: "[0.7, 0.9)",
                 0.3: "[0.3, 0.7)", 0.29: "(0.05, 0.3)", 0.051: "(0.05, 0.3)", 0.05: "[0, 0.05]",
                 0.0: "[0, 0.05]"}
        for p, label in cases.items():
            with self.subTest(p=p):
                self.assertEqual(judge.band(p), label)


S = {n: f"{n:x}" * 40 for n in range(1, 8)}   # seven distinct full shas


class JudgeShadowReportTests(JudgeShadowEnv, Fixture):
    """`judge-report` over known records in two phases of `demo` and one of `other`."""

    def setUp(self):
        super().setUp()
        self.demo = self.write_nebula([phase("a"), phase("b")])
        self.other = self.write_nebula([phase("c")], name="other")
        self.write(self.demo, "a", [
            judge_line(S[1], 0.95, latency_ms=100), review_line(S[1], "pass"),          # agree
            judge_line(S[2], 0.80, {"tests_added": 0.02}, latency_ms=200),             # vetoed
            review_line(S[2], "fail")])
        self.write(self.demo, "b", [
            review_line(S[3], "pass"),                                                  # not judged
            judge_line(S[4], 0.0, latency_ms=9999, error="timed out"), review_line(S[4], "fail"),
            judge_line(S[5], 0.50, {"claims_backed": 0.30}, latency_ms=300, input_tokens=7000),
            review_line(S[5], "fail")])                                                 # disagree
        (self.demo / "reviews").mkdir()
        (self.demo / "reviews" / "b.md").write_text("Verdict: fail\n")
        self.write(self.other, "c", [
            judge_line(S[6], 0.20, latency_ms=400), review_line(S[6], "pass"),          # unsure
            judge_line(S[7], 0.01, {"extra_q": 0.4}, latency_ms=500),                  # disagree
            review_line(S[7], "pass")])

    def write(self, neb, pid, records):
        (neb / "judgements").mkdir(exist_ok=True)
        (neb / "judgements" / f"{pid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))

    def report(self, *extra):
        code, out = self.run_cli("judge-report", "demo", *extra)
        self.assertEqual(code, 0, out)
        return json.loads(out) if "--json" in extra else out

    def test_json_for_one_nebula(self):
        data = self.report("--json")
        self.assertEqual(list(data), ["counts", "matrix", "calibration", "questions", "latency",
                                      "disagreements"])
        self.assertEqual(data["counts"], {"reviews": 5, "judged": 3, "unavailable": 1, "not_judged": 1})
        self.assertEqual(list(data["matrix"]), ["decision", "verdict_decision"])
        decision, verdict_only = data["matrix"]["decision"], data["matrix"]["verdict_decision"]
        self.assertEqual(decision["table"], {"pass": {"pass": 1, "fail": 1}, "fail": {"pass": 0, "fail": 1},
                                             "unsure": {"pass": 0, "fail": 0}})
        self.assertEqual((decision["agreed"], decision["confident"], decision["agreement"]), (2, 3, 0.6667))
        self.assertEqual(verdict_only["table"], {"pass": {"pass": 1, "fail": 2}, "fail": {"pass": 0, "fail": 0},
                                                 "unsure": {"pass": 0, "fail": 0}})
        self.assertEqual((verdict_only["agreed"], verdict_only["confident"]), (1, 3))
        self.assertEqual([(b["band"], b["pairs"], b["reviewer_passed"]) for b in data["calibration"]],
                         [("[0.9, 1]", 1, 1), ("[0.7, 0.9)", 1, 0), ("[0.3, 0.7)", 1, 0),
                          ("(0.05, 0.3)", 0, 0), ("[0, 0.05]", 0, 0)])
        self.assertEqual(data["calibration"][3]["pass_share"], None)
        self.assertEqual(list(data["questions"]), [q.id for q in judge.BASE_QUESTIONS])
        self.assertEqual(data["questions"]["claims_backed"],
                         {"passed_mean": 0.9, "passed_pairs": 1, "failed_mean": 0.6, "failed_pairs": 2,
                          "vetoes": 0})
        self.assertEqual(data["questions"]["tests_added"]["failed_mean"], 0.46)
        self.assertEqual(data["questions"]["tests_added"]["vetoes"], 1)
        self.assertEqual(data["latency"], {"median_ms": 200, "judge_calls": 3, "max_input_tokens": 7000})
        self.assertEqual(data["disagreements"], [{
            "nebula": "demo", "phase": "b", "sha": S[5], "decision": "pass", "review_verdict": "fail",
            "p_accept": 0.5, "low": {"claims_backed": 0.3},
            "review_file": str(self.demo / "reviews" / "b.md")}])

    def test_all_covers_every_nebula_of_the_repository(self):
        data = self.report("--all", "--json")
        self.assertEqual(data["counts"], {"reviews": 7, "judged": 5, "unavailable": 1, "not_judged": 1})
        decision = data["matrix"]["decision"]
        self.assertEqual(decision["table"], {"pass": {"pass": 1, "fail": 1}, "fail": {"pass": 1, "fail": 1},
                                             "unsure": {"pass": 1, "fail": 0}})
        self.assertEqual((decision["agreed"], decision["confident"]), (2, 4))
        self.assertEqual([b["pairs"] for b in data["calibration"]], [1, 1, 1, 1, 1])
        self.assertEqual(list(data["questions"])[-1], "extra_q")       # any id, not only the base seven
        self.assertEqual(data["questions"]["extra_q"],
                         {"passed_mean": 0.4, "passed_pairs": 1, "failed_mean": None, "failed_pairs": 0,
                          "vetoes": 0})
        self.assertEqual(data["latency"]["median_ms"], 300)
        self.assertEqual([(d["nebula"], d["phase"], d["decision"], d["review_file"])
                          for d in data["disagreements"]],
                         [("demo", "b", "pass", str(self.demo / "reviews" / "b.md")),
                          ("other", "c", "fail", None)])
        self.assertEqual(data["disagreements"][1]["low"], {"extra_q": 0.4})

    def test_text_has_the_six_parts_in_order(self):
        out = self.report("--all")
        heads = [l for l in out.splitlines() if re.match(r"^\d\. ", l)]
        self.assertEqual([h[:2] for h in heads], ["1.", "2.", "3.", "4.", "5.", "6."])
        lines = out.splitlines()
        self.assertEqual(lines[0], "1. Reviews: 7 (judged 5, judge unavailable 1, not judged 1)")
        self.assertIn("    agreement on pass/fail: 2 of 4 (50%)", lines)
        self.assertIn("  vetoes by question: tests_added 1", lines)
        self.assertIn("  [0.9, 1]           1             100%", lines)
        self.assertIn("  [0.7, 0.9)         1               0%", lines)
        self.assertIn("  claims_backed           0.90 (3)      0.60 (2)", lines)
        self.assertIn("  extra_q                 0.40 (1)         - (0)", lines)
        self.assertIn("5. Latency: median 300 ms over 5 answered judge calls; largest input_tokens 7000",
                      lines)
        tail = lines[lines.index("6. Disagreements: 2"):]
        self.assertEqual(tail, [
            "6. Disagreements: 2",
            f"  demo b {S[5][:10]} p(accept)=0.50: fast pass, reviewer fail",
            "    p(yes) < 0.5: claims_backed 0.30",
            f"    review: {self.demo / 'reviews' / 'b.md'}",
            f"  other c {S[7][:10]} p(accept)=0.01: fast fail, reviewer pass",
            "    p(yes) < 0.5: extra_q 0.40"])

    def test_without_all_only_the_named_nebula(self):
        out = self.report()
        self.assertTrue(out.startswith("1. Reviews: 5 (judged 3, judge unavailable 1, not judged 1)\n"), out)
        self.assertNotIn("other c", out)


class JudgeShadowEmptyReportTests(JudgeShadowEnv, Fixture):
    def test_no_pairs(self):
        self.write_nebula([phase("a")])
        code, out = self.run_cli("judge-report", "demo")
        self.assertEqual((code, out), (0, "1. Reviews: 0 (judged 0, judge unavailable 0, not judged 0)\n"
                                          "No judged reviews yet: nothing to compare.\n"))
        code, out = self.run_cli("judge-report", "demo", "--json")
        self.assertEqual(code, 0, out)
        data = json.loads(out)
        self.assertEqual(data["counts"], {"reviews": 0, "judged": 0, "unavailable": 0, "not_judged": 0})
        self.assertEqual(data["matrix"]["decision"]["confident"], 0)
        self.assertEqual([b["pairs"] for b in data["calibration"]], [0] * 5)
        self.assertEqual((data["questions"], data["disagreements"]), ({}, []))
        self.assertEqual(data["latency"], {"median_ms": None, "judge_calls": 0, "max_input_tokens": None})

    def test_unknown_nebula_exits_1(self):
        self.write_nebula([phase("a")])
        code, out = self.run_cli("judge-report", "nosuch")
        self.assertEqual(code, 1, out)
        self.assertIn("no nebula named nosuch", out)

    def test_demo_report(self):
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "fake_judge_server.py"), "--demo-report"],
                             env=os.environ.copy(), stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("1. Reviews: 6 (judged 4, judge unavailable 1, not judged 1)", run.stdout)
        self.assertIn("6. Disagreements: 1", run.stdout)
        self.assertIn("exit status 0", run.stdout)


# --------------------------------------------------------------------------
# Fast judge: the request stays inside its budget (audit-fixes, judge-budget)
# --------------------------------------------------------------------------

def many_files_diff(files: int, lines: int) -> str:
    """The fast-judge#6 fixture's diff: `files` files of `lines` added lines each."""
    return "".join(f"diff --git a/src/module_{i:02d}.py b/src/module_{i:02d}.py\n"
                   + "".join(f"+line {k} of a reasonably long change in file {i}\n" for k in range(lines))
                   for i in range(files))


def left_out(state: str, what: str) -> int:
    m = re.search(rf"^\[(\d+) {what} left out: no room\]$", state, re.M)
    return int(m.group(1)) if m else 0


class JudgeBudgetStateTests(unittest.TestCase):
    """fast-judge#6: however many diff files or proof commands, the state fits its room."""

    spec = {"goal": "Do a thing.", "done when": "- it works", "out of scope": "- nothing"}
    sha = "abc1234"

    def test_audit_judge_budget_many_diff_files_stay_within_the_room(self):
        room = 2000
        state, trimmed = judge.build_state(self.spec, {}, None, many_files_diff(60, 10), None, self.sha, room)
        kept = state.count("diff --git ")
        omitted = left_out(state, "files of the diff")
        print(f"\nfast-judge#6 fixture: state {len(state)} chars, room {room}; "
              f"{kept} diff files kept, {omitted} left out; trimmed={trimmed}")
        self.assertLessEqual(len(state), room)
        self.assertTrue(trimmed)
        self.assertGreater(kept, 0)
        self.assertEqual(kept + omitted, 60)
        self.assertNotIn("diff --git a/src/module_59.py", state)

    def test_audit_judge_budget_tiny_files_kept_whole_still_fit(self):
        room = 2000
        state, trimmed = judge.build_state(self.spec, {}, None, many_files_diff(60, 2), None, self.sha, room)
        self.assertLessEqual(len(state), room)
        self.assertTrue(trimmed)
        self.assertEqual(state.count("diff --git ") + left_out(state, "files of the diff"), 60)

    def test_audit_judge_budget_any_number_of_files_and_commands_fits(self):
        for files in (1, 5, 20, 60, 300):
            for commands in (None, 1, 10, 100):
                for room in (1200, 2000, 6000):
                    proof = None if commands is None else proof_text(
                        *((f"step {c}", 0, [f"output {k} of step {c}" for k in range(20)]) for c in range(commands)),
                        sha=self.sha)
                    with self.subTest(files=files, commands=commands, room=room):
                        state, trimmed = judge.build_state(self.spec, {"proof_sha": self.sha}, proof,
                                                           many_files_diff(files, 10), None, self.sha, room)
                        self.assertLessEqual(len(state), room)
                        files_out = left_out(state, "files? of the diff")
                        commands_out = left_out(state, "proof commands?")
                        self.assertEqual(state.count("diff --git ") + files_out, files)
                        if commands is not None:
                            self.assertEqual(state.count("\n### `step ") + commands_out, commands)
                        if files_out or commands_out:
                            self.assertTrue(trimmed)

    def test_audit_judge_budget_fits_any_room_that_holds_the_notes(self):
        for files in (1, 3, 50):
            for commands in (None, 1, 5, 40):
                proof = None if commands is None else proof_text(
                    *((f"step {c}", 0, ["out"] * 5) for c in range(commands)), sha=self.sha)
                diff = many_files_diff(files, 3)
                least = len(judge.build_state(self.spec, {}, proof, diff, None, self.sha, 0)[0])
                with self.subTest(files=files, commands=commands):
                    for room in range(least, least + 1500):
                        state, _ = judge.build_state(self.spec, {}, proof, diff, None, self.sha, room)
                        self.assertLessEqual(len(state), room)

    def test_audit_judge_budget_record_is_trimmed_when_files_are_left_out(self):
        phase_ = spec_phase()
        facts = judge.phase_facts("", None, self.sha, None, phase_)
        config = judge_config("http://127.0.0.1:9", max_chars=judge.question_chars(
            judge.questions_for(phase_, facts)) + 2000)
        with unittest.mock.patch.object(judge, "ask", side_effect=judge.JudgeUnavailable("captured")) as ask:
            record = judge.judge_phase(config, phase_, quasar.sections(phase_["body"]), facts, None,
                                       many_files_diff(60, 10), None, self.sha)
        state, questions = ask.call_args.args[1:]
        self.assertLessEqual(len(state) + judge.question_chars(questions), config.max_chars)
        self.assertGreater(left_out(state, "files of the diff"), 0)
        self.assertTrue(record["trimmed"])


# fast-judge#7's fixture (i4_repro.py): 12 long Done when items and a 6-file diff.
BUDGET_ITEM = ("judge.py builds the state from the spec, the computed facts, the proof and the diff, "
               "trims the proof and the diff to share what is left of max_chars after the question text, "
               "and records trimmed true in the judge record whenever anything had to be cut, item {n}.")
BUDGET_DONE_WHEN = "\n".join("- " + BUDGET_ITEM.format(n=n) for n in range(1, 13))
BUDGET_FILES = ["scripts/judge.py", "scripts/quasar.py", "tests/test_quasar.py", "README.md",
                "scripts/judge_setup.py", "tests/fake_judge_server.py"]


def state_section(state: str, heading: str) -> str:
    """The text of a `## ` section of the state, without its heading line."""
    return re.search(rf"^## {heading}\n(.*?)\n\n## ", state, re.M | re.S).group(1)


class JudgeBudgetQuestionTests(unittest.TestCase):
    """fast-judge#7: questions and spec leave the diff and proof room to be seen."""

    def judge_fixture(self):
        phase_ = {"body": f"# Fast verdict\n\n## Goal\n\nx\n\n## Done when\n\n{BUDGET_DONE_WHEN}\n",
                  "lands": True}
        spec = {"goal": "Ask the local model a fixed set of yes/no questions about each phase commit "
                        "and record its verdict as shadow data next to the reviewer's. " * 6,
                "done when": BUDGET_DONE_WHEN,
                "out of scope": "- Acting on the verdict.\n- Any network model.\n- Changing review. " * 8}
        diff = "".join(f"diff --git a/{f} b/{f}\n--- a/{f}\n+++ b/{f}\n@@ -1,3 +1,40 @@\n"
                       + "".join(f"+    value_{k} = compute_something(state, questions, {k})\n" for k in range(40))
                       for f in BUDGET_FILES)
        proof = ("## `python3 -m unittest tests.test_quasar`\nexit 0\n````\n"
                 + "".join(f"test_case_{k} (tests.test_quasar.T.test_case_{k}) ... ok\n" for k in range(80))
                 + "Ran 80 tests\nOK\n````\n")
        facts = {"added": [], "modified": BUDGET_FILES, "deleted": [], "tests_changed": True,
                 "proof_captured": True, "proof_sha": "abc1234", "proof_commands": 1,
                 "is_checked_sha": True, "done_when_omitted": 0}
        config = judge_config("http://127.0.0.1:9")
        with unittest.mock.patch.object(judge, "ask", side_effect=judge.JudgeUnavailable("captured")) as ask:
            record = judge.judge_phase(config, phase_, spec, facts, proof, diff, None, "abc1234")
        state, questions = ask.call_args.args[1:]
        return config, state, questions, record

    def test_audit_judge_budget_questions_and_spec_leave_room_for_the_diff(self):
        config, state, questions, record = self.judge_fixture()
        self.assertEqual(config.max_chars, judge.DEFAULT_MAX_CHARS)
        spec_chars = sum(len(state_section(state, h)) for h in ("Goal", "Done when", "Out of scope"))
        preface = len(judge.PREFACE) if state.startswith(judge.PREFACE) else 0
        used = judge.question_chars(questions) + spec_chars + preface
        diff_part = state.split("\n## Diff", 1)[1].split(judge.REPORT_HEADING, 1)[0]
        kept = [sum(1 for line in f.splitlines()[1:] if line[:1] in "+-" and line[:3] not in ("+++", "---"))
                for f in diff_part.split("diff --git ")[1:]]
        print(f"\nfast-judge#7 fixture: questions {judge.question_chars(questions)} + spec {spec_chars} "
              f"+ preface {preface} = {used} chars, {used / config.max_chars:.0%} of max_chars "
              f"{config.max_chars}; changed lines kept per diff file: {kept} of 40 each; "
              f"state {len(state)} chars, trimmed={record['trimmed']}")
        self.assertLessEqual(used, 0.55 * config.max_chars)
        self.assertEqual(len(kept), len(BUDGET_FILES))
        self.assertTrue(all(k >= 1 for k in kept), kept)
        self.assertIn("+    value_0 = compute_something", diff_part)
        self.assertLessEqual(len(state) + judge.question_chars(questions), config.max_chars)

    def test_audit_judge_budget_question_ids_and_meaning_are_unchanged(self):
        _, state, questions, _ = self.judge_fixture()
        self.assertEqual([q.id for q in questions],
                         BASE_IDS + [f"done_{n}" for n in range(1, 13)]
                         + ["tests_run_in_proof", "docs_match", "verdict"])
        self.assertTrue(all(q.type == "noul" and set(q.criteria) == {"true", "false"}
                            for q in questions if q.id != "verdict"))
        self.assertEqual(list(questions[-1].criteria), ["accept", "redo", "stop"])
        self.assertTrue(state.startswith(judge.PREFACE + "\n"))
        done_when = state_section(state, "Done when").splitlines()
        self.assertEqual(done_when, [f"{n}. " + BUDGET_ITEM.format(n=n) for n in range(1, 13)])
        for n in range(1, 13):
            self.assertEqual(questions[len(BASE_IDS) + n - 1].instructions,
                             f"Do the receipts show that Done when item {n} holds?")


class JudgeBudgetReportTests(JudgeShadowEnv, Fixture):
    """fast-judge#10: judge-report skips a malformed judgements line and says so."""

    BAD = ['{"kind": "judge", "sha": "ab' + json.dumps(review_line(S[1], "pass")),   # cut mid-write
           "[1, 2, 3]",                                                               # not an object
           json.dumps({"kind": "judge", "sha": S[2]}),                                # missing keys
           json.dumps({**review_line(S[2], "pass"), "verdict": "maybe"})]             # unknown verdict

    def setUp(self):
        super().setUp()
        self.demo = self.write_nebula([phase("a")])
        (self.demo / "judgements").mkdir()
        self.good = [judge_line(S[1], 0.95), review_line(S[1], "pass"),
                     judge_line(S[3], 0.01, {"tests_added": 0.01}), review_line(S[3], "pass")]

    def write(self, lines):
        (self.demo / "judgements" / "a.jsonl").write_text("".join(line + "\n" for line in lines))

    def report(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = quasar.main(["judge-report", "demo", *extra])
        return code, out.getvalue(), err.getvalue()

    def test_audit_judge_budget_report_skips_malformed_lines(self):
        good = [json.dumps(r) for r in self.good]
        self.write(good)
        clean = self.report(), self.report("--json")
        self.write([self.BAD[0], good[0], self.BAD[1], good[1], self.BAD[2], good[2], self.BAD[3], good[3]])
        for extra, (code, out, err) in zip(([], ["--json"]), clean):
            with self.subTest(extra=extra):
                self.assertEqual((code, err), (0, ""))
                code2, out2, err2 = self.report(*extra)
                print(f"\njudge-report {' '.join(extra)} with 4 malformed lines: exit {code2}, "
                      f"stderr: {err2.strip()}")
                self.assertEqual(code2, 0)
                self.assertEqual(out2, out)
                self.assertEqual(err2, "judge-report: skipped 4 malformed judgements lines\n")
        self.assertIn("1. Reviews: 2 (judged 2, judge unavailable 0, not judged 0)", clean[0][1])

    def test_audit_judge_budget_readable_record(self):
        for record in self.good + [judge_line(S[4], 0.0, error="timed out"), {"kind": "other"}]:
            self.assertTrue(judge.readable_record(record), record)
        bad = [None, "x", [1], {"kind": "review", "sha": 5, "verdict": "pass"},
               {**judge_line(S[1], 0.9), "verdict": {"redo": 0.1}},
               {**judge_line(S[1], 0.9), "answers": {"q": "high"}},
               {**judge_line(S[1], 0.9), "decision": "maybe"},
               {k: v for k, v in judge_line(S[1], 0.9).items() if k != "input_tokens"},
               {**judge_line(S[1], 0.9), "latency_ms": None}]
        for record in bad:
            self.assertFalse(judge.readable_record(record), record)


class JudgeBudgetProxyTests(unittest.TestCase):
    """The deferred fast-judge suggestion: a judge on this machine is asked directly."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def fake(self):
        fake = FakeJudge(answers={judge.PROBE_ID: noul(0.02)}).start()
        self.addCleanup(fake.stop)
        return fake

    def probe(self, url, proxy):
        env = {k: v for k, v in fake_judge_server.judge_env(QUASAR_JUDGE_URL=url).items()
               if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
        env.update(QUASAR_HOME=self.tmp.name, HTTP_PROXY=proxy, http_proxy=proxy)
        return fake_judge_server.run_quasar(["judge-probe"], env)

    def test_audit_judge_budget_loopback_judge_skips_the_proxy(self):
        judge_server, proxy = self.fake(), self.fake()
        port = judge_server.url.rsplit(":", 1)[1]
        for url in (judge_server.url, f"http://localhost:{port}"):
            with self.subTest(url=url):
                run = self.probe(url, proxy.url)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        print(f"\nloopback judge with HTTP_PROXY set: judge got {len(judge_server.requests)} requests "
              f"at {[r['path'] for r in judge_server.requests]}, proxy got {len(proxy.requests)}")
        self.assertEqual([r["path"] for r in judge_server.requests], ["/v1/systemone"] * 2)
        self.assertEqual(proxy.requests, [])
        for host in ("127.0.0.1", "127.8.9.10", "[::1]", "localhost"):
            self.assertTrue(judge.is_loopback(f"http://{host}:11434"), host)
        for host in ("judge.invalid", "10.0.0.1", "[::2]", "localhost.example.com"):
            self.assertFalse(judge.is_loopback(f"http://{host}:11434"), host)

    def test_audit_judge_budget_other_judge_uses_the_proxy(self):
        proxy = self.fake()
        run = self.probe("http://judge.invalid", proxy.url)
        print(f"\njudge http://judge.invalid with HTTP_PROXY at the fake server: exit {run.returncode}, "
              f"proxy got {[(r['method'], r['path']) for r in proxy.requests]}")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual([(r["method"], r["path"]) for r in proxy.requests],
                         [("POST", "http://judge.invalid/v1/systemone")])


# --------------------------------------------------------------------------
# Fast judge: the shadow verdict on the review page
# --------------------------------------------------------------------------

class JudgePageTests(JudgeShadowEnv, Fixture):
    """Each phase card shows its latest judge line, compared with the review paired with it."""

    SHA, OTHER = "a" * 40, "b" * 40

    def setUp(self):
        super().setUp()
        self.neb = quasar.Nebula("demo")
        self.write_nebula([phase("a"), phase("b", deps=("a",))])

    def write(self, *records, pid="a"):
        self.neb.judgements_dir.mkdir(exist_ok=True)
        (self.neb.judgements_dir / f"{pid}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in records))

    def sections(self):
        return quasar.nebula_page(self.neb)["sections"]

    def judge_section(self, pid="a"):
        found = [s for s in self.sections() if s["id"] == f"phase-{pid}-judge"]
        return found[0] if found else None

    def summary(self, *records):
        self.write(*records)
        return self.judge_section()["parts"][1]["summary"]

    def test_section_shape(self):
        self.write(judge_line(self.SHA, 0.91), review_line(self.SHA, "pass"))
        section = self.judge_section()
        self.assertEqual({k: section[k] for k in ("kind", "parent", "path")},
                         {"kind": "human", "parent": "phase-a", "path": "Phase 1: Phase a › Fast judge"})
        self.assertEqual(section["parts"], [
            "### Fast judge (shadow)",
            {"summary": "pass · p(accept)=0.91 · `nimble` · agrees with the reviewer (pass)",
             "body": 'No question was answered "no".'}])
        self.assertIsNone(self.judge_section("b"))

    def test_placed_after_the_review(self):
        self.write(judge_line(self.SHA, 0.91))
        self.neb.proofs_dir.mkdir()
        (self.neb.proofs_dir / "a.md").write_text("# Proof: Phase a\n\nCommit: `" + self.SHA + "`\n")
        ids = [s["id"] for s in self.sections() if s["parent"] == "phase-a"]
        # no review yet: the judge takes the review's place, after the human sections
        self.assertEqual(ids[ids.index("phase-a-judge") - 1:ids.index("phase-a-judge") + 2],
                         ["phase-a-done-when", "phase-a-judge", "phase-a-proof"])
        self.neb.reviews_dir.mkdir()
        (self.neb.reviews_dir / "a.md").write_text(f"Verdict: pass at {self.SHA}\n\nVERDICT: PASS\n")
        ids = [s["id"] for s in self.sections() if s["parent"] == "phase-a"]
        self.assertEqual(ids[ids.index("phase-a-review"):ids.index("phase-a-review") + 3],
                         ["phase-a-review", "phase-a-judge", "phase-a-proof"])

    def test_comparisons(self):
        cases = {
            "agrees on fail": ((judge_line(self.SHA, 0.01), review_line(self.SHA, "fail")),
                               "fail · p(accept)=0.01 · `nimble` · agrees with the reviewer (fail)"),
            "disagrees": ((judge_line(self.SHA, 0.91), review_line(self.SHA, "fail")),
                          "pass · p(accept)=0.91 · `nimble` · disagrees: reviewer fail"),
            "unsure": ((judge_line(self.SHA, 0.2), review_line(self.SHA, "pass")),
                       "unsure · p(accept)=0.20 · `nimble` · unsure, no comparison"),
            "no review line": ((judge_line(self.SHA, 0.91),),
                               "pass · p(accept)=0.91 · `nimble` · not reviewed yet"),
            "review of another sha": ((judge_line(self.SHA, 0.91), review_line(self.OTHER, "fail")),
                                      "pass · p(accept)=0.91 · `nimble` · not reviewed yet"),
            "review before the judge line": ((review_line(self.SHA, "fail"), judge_line(self.SHA, 0.91)),
                                             "pass · p(accept)=0.91 · `nimble` · not reviewed yet"),
            "first review after it": ((judge_line(self.SHA, 0.91), review_line(self.SHA, "fail"),
                                       review_line(self.SHA, "pass")),
                                      "pass · p(accept)=0.91 · `nimble` · disagrees: reviewer fail"),
            "latest judge line": ((judge_line(self.OTHER, 0.01), review_line(self.OTHER, "fail"),
                                   judge_line(self.SHA, 0.91)),
                                  "pass · p(accept)=0.91 · `nimble` · not reviewed yet"),
        }
        for name, (records, summary) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.summary(*records), summary)

    def test_review_file_is_not_used(self):
        self.neb.reviews_dir.mkdir()
        (self.neb.reviews_dir / "a.md").write_text(f"Verdict: fail at {self.SHA}\n\nVERDICT: FAIL\n")
        self.assertEqual(self.summary(judge_line(self.SHA, 0.91)),
                         "pass · p(accept)=0.91 · `nimble` · not reviewed yet")

    def test_low_answers_listed(self):
        self.write(judge_line(self.SHA, 0.62, {"tests_added": 0.02, "done_evidence": 0.49, "in_scope": 0.5}))
        part = self.judge_section()["parts"][1]
        self.assertTrue(part["summary"].startswith("fail · p(accept)=0.62"), part["summary"])
        self.assertEqual(part["body"], "- `tests_added` p(yes)=0.02\n- `done_evidence` p(yes)=0.49")

    def test_error(self):
        error = "connection refused: http://127.0.0.1:11434/v1/systemone (is the server running?)"
        self.write(judge_line(self.SHA, 0.9), review_line(self.SHA, "pass"),
                   judge_line(self.OTHER, 0.0, error=error))
        part = self.judge_section()["parts"][1]
        self.assertEqual(part["summary"], f"judge unavailable: {error}")
        self.assertNotIn("p(yes)", part["body"])

    def test_no_judge_line_no_section(self):
        self.assertIsNone(self.judge_section())
        self.write(review_line(self.SHA, "pass"))
        self.assertIsNone(self.judge_section())
        self.write()
        self.assertIsNone(self.judge_section())

    def test_rendered_on_the_served_page(self):
        self.write(judge_line(self.SHA, 0.91), review_line(self.SHA, "pass"))
        doc = view.build_doc(lambda n: quasar.nebula_page(self.neb, n), [])
        [section] = [s for s in doc["sections"] if s["id"] == "phase-a-judge"]
        self.assertIn("<summary>pass · p(accept)=0.91 · <code>nimble</code> · agrees with the reviewer "
                      "(pass)</summary>", section["html"])

    def test_demo_page(self):
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "fake_judge_server.py"), "--demo-page"],
                             env=os.environ.copy(), stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('"id": "phase-greet-judge"', run.stdout)
        self.assertIn("agrees with the reviewer (pass)", run.stdout)
        self.assertIn("disagrees: reviewer pass", run.stdout)


class JudgePageDocsTests(unittest.TestCase):
    """README's fast judge section names what the code has, with the code's defaults."""

    def setUp(self):
        text = (ROOT / "README.md").read_text()
        self.section = re.search(r"(?ms)^## Fast judge \(shadow mode\)\n(.*?)^## ", text).group(1)

    def test_every_config_key_with_its_default(self):
        import judge_setup
        defaults = {"url": f"`{judge.DEFAULT_URL}`", "model": f"`{judge.DEFAULT_MODEL}`", "api_key": "none",
                    "timeout": f"`{judge.DEFAULT_TIMEOUT:g}`", "accept": f"`{judge.DEFAULT_ACCEPT:.2f}`",
                    "reject": f"`{judge.DEFAULT_REJECT:.2f}`", "max_chars": f"`{judge.DEFAULT_MAX_CHARS}`",
                    "max_input_tokens": f"`{judge.DEFAULT_MAX_INPUT_TOKENS}`"}
        self.assertEqual(set(defaults), set(judge.KEYS))
        for key, (var, _) in judge.KEYS.items():
            with self.subTest(key):
                self.assertRegex(self.section, rf"\| `{key}` \| `{var}` \| {re.escape(defaults[key])} \|")
        self.assertIn(f"`QUASAR_JUDGE_SETUP_WAIT` (default `{judge_setup.SERVER_WAIT_SECONDS}`", self.section)
        self.assertIn("Ollama " + ".".join(map(str, judge_setup.MIN_VERSION)) + " or later", self.section)
        code = "\n".join(p.read_text() for p in (ROOT / "scripts").glob("*.py"))
        for var in set(re.findall(r"QUASAR_JUDGE_[A-Z_]+", self.section)):
            with self.subTest(var):
                self.assertIn(f'"{var}"', code)

    def test_every_question_id(self):
        ids = [q.id for q in judge.BASE_QUESTIONS] + ["done_1", judge.TESTS_RUN_IN_PROOF.id,
                                                      judge.DOCS_MATCH.id, judge.VERDICT_QUESTION.id]
        listed = re.findall(r"(?m)^- `(\w+)`", self.section)
        self.assertEqual(listed, ids)
        self.assertIn(f"up to {judge.DONE_WHEN_CAP}", self.section)

    def test_commands_and_options_exist(self):
        parser = quasar.build_parser()
        subparsers = next(a for a in parser._actions if isinstance(a, quasar.argparse._SubParsersAction))
        text = (ROOT / "README.md").read_text()
        for command, options in (("judge-setup", ["--dry-run", "--home"]), ("judge-stop", ["--home"]),
                                 ("judge-probe", []), ("judge", ["--notes"]),("judge-report", ["--all", "--json"])):
            with self.subTest(command):
                self.assertRegex(text, rf"quasar\.py {command}(?![\w-])")
                known = {o for a in subparsers.choices[command]._actions for o in a.option_strings}
                self.assertLessEqual(set(options), known)


# --------------------------------------------------------------------------
# Fast judge: judge-setup and judge-stop on fake machines
# --------------------------------------------------------------------------

FakeOllama = fake_judge_server.FakeOllama
NIMBLE = ("nimble:latest",)
STEPS = ["config", "binary", "version", "server", "model", "probe"]
CHANGING = ("install", "upgrade", "services start", "services restart", "services stop",
            "serve", "pull", "stop", "curl", "install.sh")


class JudgeSetupCase(unittest.TestCase):
    """Helpers: a fake machine (fake executables and state files), a fake
    server that serves its Ollama routes and the probe, and quasar.py run in
    a subprocess with PATH, QUASAR_HOME and QUASAR_JUDGE_PLATFORM set."""

    def machine(self, **kwargs) -> FakeOllama:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        machine = FakeOllama(Path(tmp.name) / "machine", **kwargs)
        self.addCleanup(machine.cleanup)
        return machine

    def fake(self, machine, p_yes=0.02) -> FakeJudge:
        fake = FakeJudge(answers={judge.PROBE_ID: noul(p_yes)}, model="nimble:latest",
                         ollama_dir=machine.dir).start()
        self.addCleanup(fake.stop)
        return fake

    def env(self, machine, platform="darwin", url=True, wait=5.0, **extra):
        """url=True: the fake server's URL (a new fake if there is none yet);
        None: leave QUASAR_JUDGE_URL unset (the no-config cases)."""
        if url is True:
            if not hasattr(self, "server"):
                self.server = self.fake(machine)
            url = self.server.url
        return {**machine.env(platform, url=url, wait=wait), **extra}

    def quasar(self, env, *args):
        run = fake_judge_server.run_quasar(list(args), env)
        return run.returncode, run.stdout + run.stderr

    def steps(self, out):
        """[(step, status)] for each 'setup: <step>: <status>: ...' line."""
        lines = [line.split(": ", 3) for line in out.splitlines() if line.startswith("setup: ")]
        for parts in lines:
            if parts[1] != "stopped":
                self.assertEqual(len(parts), 4, parts)
                self.assertIn(parts[2], ("ok", "done", "skipped", "failed"), parts)
        return [tuple(parts[1:3]) for parts in lines]

    def state(self, machine):
        path = machine.home / "judge-server.json"
        return json.loads(path.read_text()) if path.exists() else None

    def assert_steps(self, out, expected):
        self.assertEqual(self.steps(out), [tuple(e.split(":")) for e in expected], out)


class JudgeSetupStateTests(JudgeSetupCase):
    """judge-setup in each machine state: the commands it runs, in order."""

    def test_everything_ready(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", brew=True, brew_service="started",
                         models=NIMBLE)
        env = self.env(m)
        (m.home / "judge.json").write_text(json.dumps({"url": self.server.url}))
        code, out = self.quasar(env, "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:ok", "binary:ok", "version:ok", "server:ok", "model:ok", "probe:ok"])
        self.assertEqual(m.commands(), ["ollama --version"])
        self.assertIsNone(self.state(m))
        self.assertEqual(len(out.splitlines()), 6, out)
        self.assertEqual([r["path"] for r in self.server.requests][-1], "/v1/systemone")

    def test_missing_on_macos_with_homebrew(self):
        m = self.machine(brew=True, models=NIMBLE)
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:done", "version:ok", "server:done", "model:ok", "probe:ok"])
        self.assertEqual(m.commands(), ["brew install ollama", "ollama --version", "brew services list",
                                        "brew services start ollama"])
        self.assertEqual(self.state(m)["method"], "brew")

    def test_missing_on_macos_without_homebrew(self):
        m = self.machine()
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 1, out)
        self.assert_steps(out, ["config:done", "binary:failed"])
        self.assertIn("https://ollama.com/download", out)
        self.assertEqual(m.commands(), [])

    def test_missing_on_linux_with_passwordless_sudo(self):
        m = self.machine(sudo=True, models=NIMBLE)
        code, out = self.quasar(self.env(m, platform="linux"), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:done", "version:ok", "server:done", "model:ok", "probe:ok"])
        self.assertEqual(m.commands(), ["sudo -n true", "curl -fsSL https://ollama.com/install.sh",
                                        "install.sh", "ollama --version", "ollama serve"])

    @unittest.skipIf(os.geteuid() == 0, "as root the installer needs no sudo")
    def test_missing_on_linux_without_passwordless_sudo(self):
        m = self.machine(models=NIMBLE)
        code, out = self.quasar(self.env(m, platform="linux"), "judge-setup")
        self.assertEqual(code, 1, out)
        self.assert_steps(out, ["config:done", "binary:failed"])
        self.assertIn("run: curl -fsSL https://ollama.com/install.sh | sh", out)
        self.assertEqual(m.commands(), ["sudo -n true"])

    def test_missing_on_linux_with_homebrew(self):
        m = self.machine(brew=True, models=NIMBLE)
        code, out = self.quasar(self.env(m, platform="linux"), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assertEqual(m.commands()[0], "brew install ollama")
        self.assertNotIn("sudo -n true", m.commands())

    def test_too_old_with_homebrew(self):
        m = self.machine(ollama="0.30.1", brew=True, brew_service="none", models=NIMBLE)
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:done", "server:done", "model:ok", "probe:ok"])
        self.assertIn("0.30.1 -> 0.40.19", out)
        self.assertEqual(m.commands(), ["ollama --version", "brew upgrade ollama", "ollama --version",
                                        "brew services list", "brew services start ollama"])

    def test_too_old_on_linux(self):
        m = self.machine(ollama="0.30.1", sudo=True, models=NIMBLE)
        code, out = self.quasar(self.env(m, platform="linux"), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assertEqual(m.commands(), ["ollama --version", "sudo -n true",
                                        "curl -fsSL https://ollama.com/install.sh", "install.sh",
                                        "ollama --version", "ollama serve"])

    def test_server_not_running_homebrew(self):
        m = self.machine(ollama="0.40.19", brew=True, brew_service="none", models=NIMBLE)
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:done", "model:ok", "probe:ok"])
        self.assertEqual(m.commands(), ["ollama --version", "brew services list", "brew services start ollama"])
        state = self.state(m)
        self.assertEqual((state["started_by"], state["method"], state["pid"]), ("quasar", "brew", None))
        self.assertRegex(state["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_server_not_running_no_homebrew(self):
        m = self.machine(ollama="0.40.19", models=NIMBLE)
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:done", "model:ok", "probe:ok"])
        self.assertEqual(m.commands(), ["ollama --version", "ollama serve"])
        state = self.state(m)
        self.assertEqual((state["started_by"], state["method"]), ("quasar", "serve"))
        self.assertEqual(state["pid"], m.serve_pid())
        self.assertTrue((m.home / "ollama.log").exists())

    def test_server_never_answers(self):
        m = self.machine(ollama="0.40.19", models=NIMBLE)
        binary = m.bin / "ollama"
        text = binary.read_text().replace('rm -f "$D/server-down"', ':')
        binary.unlink()   # a link to the shared, read-only fake
        binary.write_text(text)
        binary.chmod(0o755)
        code, out = self.quasar(self.env(m, wait=0.5), "judge-setup")
        self.assertEqual(code, 1, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:failed"])
        self.assertIn("within 0.5 s", out)

    def assert_users_brew_service_left_alone(self, m, out):
        """Setup failed at the server step asking the user to restart their own
        service, claimed nothing, and judge-stop leaves the service up."""
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:failed"])
        self.assertIn("quasar didn't start it; restart it yourself: brew services restart ollama", out)
        self.assertEqual(m.commands(), ["ollama --version", "brew services list"])
        self.assertIsNone(self.state(m))
        (m.dir / "commands.log").write_text("")
        code, out = self.quasar(self.env(m), "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertIn("stop: server: skipped: quasar didn't start it", out)
        self.assertEqual(m.commands(), ["ollama stop nimble"])
        self.assertEqual((m.dir / "brew-service").read_text(), "started\n")

    def test_audit_judge_setup_stale_users_brew_service_is_not_claimed(self):
        # fast-judge#3: a stale server that is the user's started Homebrew service
        m = self.machine(ollama="0.40.19", server="0.32.15", brew=True, brew_service="started",
                         models=NIMBLE)
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 1, out)
        self.assertIn("ollama 0.32.15 was running, older than 0.40.19, but the Homebrew ollama "
                      "service is started", out)
        self.assert_users_brew_service_left_alone(m, out)
        self.assertFalse((m.dir / "server-down").exists())

    def test_audit_judge_setup_silent_users_brew_service_is_not_claimed(self):
        # fast-judge#4: /api/version doesn't answer, brew lists the user's service as started
        m = self.machine(ollama="0.40.19", brew=True, brew_service="started", models=NIMBLE)
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 1, out)
        self.assertIn("didn't answer, but the Homebrew ollama service is started", out)
        self.assert_users_brew_service_left_alone(m, out)

    def test_audit_judge_setup_brew_service_quasar_recorded_is_restarted(self):
        for case, server in (("stale", "0.32.15"), ("not answering", None)):
            with self.subTest(case=case):
                m = self.machine(ollama="0.40.19", server=server, brew=True, brew_service="started",
                                 models=NIMBLE)
                (m.home / "judge-server.json").write_text(json.dumps(
                    {"started_by": "quasar", "method": "brew", "pid": None, "at": "2026-12-02T10:00:00Z"}))
                env = self.env(m)
                code, out = self.quasar(env, "judge-setup")
                self.assertEqual(code, 0, out)
                self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:done",
                                        "model:ok", "probe:ok"])
                self.assertEqual(m.commands(), ["ollama --version", "brew services list",
                                                "brew services restart ollama"])
                self.assertEqual(self.state(m)["method"], "brew")
                (m.dir / "commands.log").write_text("")
                code, out = self.quasar(env, "judge-stop")
                self.assertEqual(code, 0, out)
                self.assertEqual(m.commands(), ["ollama stop nimble", "brew services stop ollama"])
                self.assertIsNone(self.state(m))
                del self.server

    def test_stale_server_quasar_started(self):
        m = self.machine(ollama="0.40.19", server="0.32.15", models=NIMBLE)
        old = subprocess.Popen([str(m.bin / "ollama"), "serve"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, start_new_session=True, env=m.env("darwin"))
        self.addCleanup(old.wait)
        self.addCleanup(lambda: old.poll() is None and old.kill())
        deadline = time.monotonic() + 10
        while m.serve_pid() != old.pid and time.monotonic() < deadline:
            time.sleep(0.02)
        (m.dir / "server-version").write_text("0.32.15\n")
        (m.dir / "commands.log").write_text("")
        (m.home / "judge-server.json").write_text(json.dumps(
            {"started_by": "quasar", "method": "serve", "pid": old.pid, "at": "2026-12-02T10:00:00Z"}))
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:done", "model:ok", "probe:ok"])
        self.assertEqual(m.commands(), ["ollama --version", "ollama serve"])
        self.assertEqual(old.wait(timeout=10), -signal.SIGTERM)
        state = self.state(m)
        self.assertEqual(state["method"], "serve")
        self.assertNotEqual(state["pid"], old.pid)
        self.assertEqual(state["pid"], m.serve_pid())

    def test_stale_server_someone_elses(self):
        m = self.machine(ollama="0.40.19", server="0.32.15", brew=True, brew_service="none",
                         models=NIMBLE)
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 1, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:failed"])
        self.assertIn("quasar didn't start it", out)
        self.assertEqual(m.commands(), ["ollama --version", "brew services list"])
        self.assertIsNone(self.state(m))

    def test_nimble_missing(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", models=("qwen3:8b",))
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:ok", "model:done", "probe:ok"])
        self.assertEqual(m.commands(), ["ollama --version", "ollama pull nimble"])
        progress = [line for line in out.splitlines() if "%" in line]
        self.assertEqual([re.search(r"(\d+)%", line).group(1) for line in progress],
                         [str(p) for p in range(0, 101, 10)], out)
        self.assertIn("  success", out.splitlines())
        self.assertIsNone(self.state(m))

    def test_judge_is_off_without_config_or_enable(self):
        m = self.machine(ollama="0.30.1")
        code, out = self.quasar(self.env(m, url=None), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:skipped"])
        self.assertIn("the fast judge is off", out)
        self.assertFalse((m.home / "judge.json").exists())
        self.assertEqual(m.commands(), [])

    def test_config_missing(self):
        m = self.machine(ollama="0.30.1")
        code, out = self.quasar(self.env(m, url=None), "judge-setup", "--enable")
        self.assertEqual(code, 1, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:failed"])
        self.assertEqual(json.loads((m.home / "judge.json").read_text()),
                         {"url": judge.DEFAULT_URL, "model": judge.DEFAULT_MODEL})
        self.assertEqual(m.commands(), ["ollama --version"])

    def test_config_missing_uses_the_url_variable(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", models=NIMBLE)
        env = self.env(m)
        code, out = self.quasar(env, "judge-setup")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads((m.home / "judge.json").read_text()),
                         {"url": self.server.url, "model": judge.DEFAULT_MODEL})

    def test_config_present_is_untouched(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", models=NIMBLE)
        env = self.env(m)
        text = json.dumps({"url": self.server.url, "timeout": 30}, indent=4)
        (m.home / "judge.json").write_text(text)
        code, out = self.quasar(env, "judge-setup")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.steps(out)[0], ("config", "ok"))
        self.assertEqual((m.home / "judge.json").read_text(), text)

    def test_non_ollama_config_runs_only_the_probe(self):
        m = self.machine(ollama="0.30.1", brew=True)
        code, out = self.quasar(self.env(m, QUASAR_JUDGE_MODEL="jev-1"), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:skipped", "version:skipped", "server:skipped",
                                "model:skipped", "probe:ok"])
        self.assertIn("quasar doesn't manage this server", out)
        self.assertEqual(m.commands(), [])
        self.assertEqual([r["path"] for r in self.server.requests], ["/v1/systemone"])

    def test_tagged_model_is_managed(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", models=("nimble:9b",))
        code, out = self.quasar(self.env(m, QUASAR_JUDGE_MODEL="nimble:9b"), "judge-setup")
        self.assertEqual(code, 0, out)
        self.assertEqual(m.commands(), ["ollama --version"])


class JudgeSetupContractTests(JudgeSetupCase):
    """One line per step, stopping at the first failure; exit codes; --dry-run."""

    def test_probe_wrong_answer_fails(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", models=NIMBLE)
        self.server = self.fake(m, p_yes=0.97)
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 1, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:ok", "model:ok", "probe:failed"])
        self.assertIn("0.970", out)

    def test_invalid_config(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", models=NIMBLE)
        (m.home / "judge.json").write_text("{not json")
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 1, out)
        self.assertEqual(out.splitlines()[0].split(": ")[:3], ["setup", "config", "failed"])
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertEqual(m.commands(), [])

    def test_audit_judge_setup_dry_run_changes_nothing(self):
        m = self.machine(ollama="0.40.19", server="0.32.15", brew=True, brew_service="started")
        code, out = self.quasar(self.env(m), "judge-setup", "--dry-run")
        self.assertEqual(code, 1, out)
        self.assert_steps(out, ["config:skipped", "binary:ok", "version:ok", "server:failed"])
        self.assertIn("would write", out)
        self.assertIn("restart it yourself: brew services restart ollama", out)
        self.assertEqual(m.commands(), ["ollama --version", "brew services list"])
        self.assertEqual(sorted(p.name for p in m.home.iterdir()), [])
        self.assertNotIn("/v1/systemone", [r["path"] for r in self.server.requests])

    def test_dry_run_on_an_empty_machine(self):
        for platform, args in (("darwin", dict(brew=True)), ("linux", dict(sudo=True))):
            with self.subTest(platform=platform):
                m = self.machine(**args)
                code, out = self.quasar(self.env(m, platform=platform), "judge-setup", "--dry-run")
                self.assertEqual(code, 1, out)
                self.assertEqual(len(self.steps(out)), 6, out)
                self.assertIn("would run", out)
                self.assertFalse([c for c in m.commands() if any(w in c for w in CHANGING)], m.commands())
                self.assertEqual(list(m.home.iterdir()), [])

    def test_dry_run_when_ready_probes(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", models=NIMBLE)
        env = self.env(m)
        (m.home / "judge.json").write_text(json.dumps({"url": self.server.url}))
        code, out = self.quasar(env, "judge-setup", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:ok", "binary:ok", "version:ok", "server:ok", "model:ok", "probe:ok"])
        self.assertEqual(m.commands(), ["ollama --version"])

    def test_version_parsing(self):
        import judge_setup
        self.assertEqual(judge_setup.binary_version(
            "ollama version is 0.32.15\nWarning: client version is 0.40.19\n"), (0, 40, 19))
        self.assertEqual(judge_setup.binary_version(
            "Warning: client version is 0.40.19\nollama version is 0.32.15\n"), (0, 40, 19))
        self.assertEqual(judge_setup.binary_version("ollama version is 0.36.0-rc1"), (0, 36, 0))
        self.assertIsNone(judge_setup.binary_version("no version here"))


class JudgeSetupStopTests(JudgeSetupCase):
    """judge-stop: unload always (managed config), stop only a quasar-started server."""

    def test_no_config_does_nothing(self):
        m = self.machine(ollama="0.40.19", server="0.40.19")
        code, out = self.quasar(self.env(m, url=None), "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertEqual(m.commands(), [])
        self.assertEqual(list(m.home.iterdir()), [])

    def test_non_ollama_config_does_nothing(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", brew=True)
        (m.home / "judge-server.json").write_text(json.dumps(
            {"started_by": "quasar", "method": "brew", "pid": None, "at": "2026-12-02T10:00:00Z"}))
        code, out = self.quasar(self.env(m, url="https://jev.example.com"), "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertEqual(m.commands(), [])
        self.assertFalse((m.home / "judge-stop.marker").exists())
        self.assertTrue((m.home / "judge-server.json").exists())

    def test_invalid_config(self):
        m = self.machine(ollama="0.40.19")
        (m.home / "judge.json").write_text("[]")
        code, out = self.quasar(self.env(m), "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertTrue(out.startswith("stop: invalid config: "), out)
        self.assertEqual(m.commands(), [])

    def test_server_someone_else_started_stays_up(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", brew=True, brew_service="started")
        code, out = self.quasar(self.env(m), "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertEqual(m.commands(), ["ollama stop nimble"])
        self.assertTrue((m.home / "judge-stop.marker").exists())
        self.assertIn("stop: server: skipped", out)

    def test_audit_judge_setup_stop_without_permission_keeps_the_record(self):
        import judge_setup
        m = self.machine(ollama="0.40.19", server="0.40.19")
        state = json.dumps({"started_by": "quasar", "method": "serve", "pid": 4242,
                            "at": "2026-12-02T10:00:00Z"})
        (m.home / "judge-server.json").write_text(state)
        lines = []
        with unittest.mock.patch.object(judge_setup.os, "kill",
                                        side_effect=PermissionError(1, "Operation not permitted")), \
                unittest.mock.patch.object(judge_setup, "is_ollama_process", return_value=True):
            judge_setup.stop(m.home, self.env(m), out=lines.append)
        server = [line for line in lines if line.startswith("stop: server: ")]
        self.assertEqual(len(server), 1, lines)
        self.assertTrue(server[0].startswith("stop: server: failed: can't stop ollama serve (pid 4242): "),
                        server)
        self.assertIn("Operation not permitted", server[0])
        self.assertEqual((m.home / "judge-server.json").read_text(), state)
        self.assertEqual(m.commands(), ["ollama stop nimble"])

    def test_unload_failure_still_exits_0(self):
        m = self.machine(ollama="0.40.19")
        code, out = self.quasar(self.env(m), "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertIn("stop: unload: skipped", out)

    def test_stops_a_brew_service_setup_started(self):
        m = self.machine(ollama="0.40.19", brew=True, brew_service="none", models=NIMBLE)
        env = self.env(m)
        self.assertEqual(self.quasar(env, "judge-setup")[0], 0)
        (m.dir / "commands.log").write_text("")
        code, out = self.quasar(env, "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertEqual(m.commands(), ["ollama stop nimble", "brew services stop ollama"])
        self.assertIsNone(self.state(m))
        self.assertTrue((m.dir / "server-down").exists())

    def test_stops_ollama_serve_setup_started(self):
        m = self.machine(ollama="0.40.19", models=NIMBLE)
        env = self.env(m)
        self.assertEqual(self.quasar(env, "judge-setup")[0], 0)
        pid = self.state(m)["pid"]
        self.assertTrue(is_running(pid))
        (m.dir / "commands.log").write_text("")
        code, out = self.quasar(env, "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertIn(f"stop: server: done: stopped ollama serve (pid {pid})", out)
        self.assertEqual(m.commands(), ["ollama stop nimble"])
        self.assertFalse(is_running(pid))
        self.assertIsNone(self.state(m))

    def test_recorded_pid_that_is_not_ollama_is_not_killed(self):
        m = self.machine(ollama="0.40.19", server="0.40.19")
        other = subprocess.Popen(["sleep", "60"], stdin=subprocess.DEVNULL)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        (m.home / "judge-server.json").write_text(json.dumps(
            {"started_by": "quasar", "method": "serve", "pid": other.pid, "at": "2026-12-02T10:00:00Z"}))
        code, out = self.quasar(self.env(m), "judge-stop")
        self.assertEqual(code, 0, out)
        self.assertIn(f"pid {other.pid} is no longer an ollama process", out)
        self.assertIsNone(other.poll())
        self.assertFalse((m.home / "judge-server.json").exists())

    def test_stop_during_a_slow_pull(self):
        m = self.machine(ollama="0.40.19", pull_delay=0.2)
        env = self.env(m)
        setup = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "quasar.py"), "judge-setup"],
                                 env=env, cwd=env["QUASAR_HOME"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: setup.poll() is None and setup.kill())
        deadline = time.monotonic() + 30
        while "ollama pull nimble" not in m.commands() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("ollama pull nimble", m.commands())
        pid = self.state(m)["pid"]
        code, stop_out = self.quasar(env, "judge-stop")
        self.assertEqual(code, 0, stop_out)
        self.assertIn(f"stopped ollama serve (pid {pid})", stop_out)
        out, _ = setup.communicate(timeout=60)
        self.assertEqual(setup.returncode, 1, out)
        self.assertEqual(out.splitlines()[-1], "setup: stopped: judge-stop ran during setup", out)
        self.assertNotIn(("probe", "ok"), self.steps(out))
        self.assertNotIn("/v1/systemone", [r["path"] for r in self.server.requests])
        self.assertFalse(is_running(pid))
        self.assertIsNone(self.state(m))

    def test_judge_home_setup_and_stop_use_only_the_given_home(self):
        m = self.machine(ollama="0.40.19", models=NIMBLE)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        scratch = Path(tmp.name) / "judge-home"
        env = self.env(m)
        code, out = self.quasar(env, "judge-setup", "--enable", "--home", str(scratch))
        self.assertEqual(code, 0, out)
        self.assert_steps(out, ["config:done", "binary:ok", "version:ok", "server:done", "model:ok", "probe:ok"])
        self.assertEqual(list(m.home.iterdir()), [])
        self.assertEqual(sorted(p.name for p in scratch.iterdir()),
                         ["judge-server.json", "judge.json", "ollama.log"])
        self.assertEqual(json.loads((scratch / "judge.json").read_text())["url"], self.server.url)
        pid = json.loads((scratch / "judge-server.json").read_text())["pid"]
        self.assertEqual(pid, m.serve_pid())

        code, out = self.quasar(env, "judge-stop", "--home", str(scratch))
        self.assertEqual(code, 0, out)
        self.assertIn(f"stop: server: done: stopped ollama serve (pid {pid})", out)
        self.assertFalse(is_running(pid))
        self.assertEqual(list(m.home.iterdir()), [])
        self.assertEqual(sorted(p.name for p in scratch.iterdir()),
                         ["judge-stop.marker", "judge.json", "ollama.log"])

    def test_judge_home_stop_leaves_the_users_own_server_up(self):
        m = self.machine(ollama="0.40.19", models=NIMBLE)
        users = subprocess.Popen([str(m.dir / "libexec" / "ollama"), "60"], stdin=subprocess.DEVNULL,
                                 start_new_session=True)
        self.addCleanup(users.wait)
        self.addCleanup(lambda: users.poll() is None and users.kill())
        env = self.env(m)
        own = {"judge.json": json.dumps({"url": self.server.url}),
               "judge-server.json": json.dumps({"started_by": "quasar", "method": "serve",
                                                "pid": users.pid, "at": "2026-12-02T10:00:00Z"})}
        for name, text in own.items():
            (m.home / name).write_text(text)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        scratch = Path(tmp.name)
        code, out = self.quasar(env, "judge-setup", "--enable", "--home", str(scratch))
        self.assertEqual(code, 0, out)
        pid = json.loads((scratch / "judge-server.json").read_text())["pid"]
        self.assertNotEqual(pid, users.pid)

        code, out = self.quasar(env, "judge-stop", "--home", str(scratch))
        self.assertEqual(code, 0, out)
        self.assertIn(f"stop: server: done: stopped ollama serve (pid {pid})", out)
        self.assertFalse(is_running(pid))
        self.assertIsNone(users.poll())
        self.assertEqual({p.name: p.read_text() for p in m.home.iterdir()}, own)

    def test_marker_before_setup_starts_is_ignored(self):
        m = self.machine(ollama="0.40.19", server="0.40.19", models=NIMBLE)
        (m.home / "judge-stop.marker").touch()
        os.utime(m.home / "judge-stop.marker", (time.time() - 60, time.time() - 60))
        code, out = self.quasar(self.env(m), "judge-setup")
        self.assertEqual(code, 0, out)

    def test_demo(self):
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "fake_judge_server.py"), "--demo-setup"],
                             env=os.environ.copy(), stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.count("exit status 0"), 4, run.stdout)
        self.assertIn("brew services restart ollama", run.stdout)
        self.assertIn("stop: server: done: stopped ollama serve", run.stdout)


REQUEST = """\
> (2026-12-02, the user) make it fasterr, the PRIVATE-WORDS-7f3 bit matters most
>
> (2026-12-02, ticket ABC-12) Startup takes 9s; it should take under 2.
"""

DEFECT_REPORT = """\
SPEC-DEFECT
Criterion: `make` prints the version
Why: the repository has no Makefile, and no phase creates one.
Suggested fix: run `python3 setup.py --version` instead.
"""


class VerbatimHandoffTests(JudgeShadowEnv, Fixture):
    """The user's Request reaches only the agents and page that should see it, and a coder's
    SPEC-DEFECT report is kept word for word."""

    def write_request(self, d):
        path = d / "nebula.md"
        path.write_text(path.read_text().replace("## Goal\n", f"## Request\n{REQUEST}\n## Goal\n"))

    def page(self):
        return quasar.nebula_page(quasar.Nebula("demo"))["sections"]

    def ledger_sets(self, d):
        return [e for e in (json.loads(line) for line in (d / "ledger.jsonl").read_text().splitlines())
                if e["event"] == "set"]

    def write_defect(self, text, name="defect.md"):
        path = Path(self.tmp.name) / name
        path.write_text(text)
        return str(path)

    def test_verbatim_request_is_in_no_pr_body(self):
        d = self.write_nebula([phase("a"), phase("b", ["a"])])
        self.write_request(d)
        self.pass_phase("a", "a.txt", note="a.txt exists.")
        self.pass_phase("b", "b.txt")
        for argv in (["summary", "demo"], ["summary", "demo", "--phase", "a"],
                     ["summary", "demo", "--phase", "b"]):
            code, out = self.run_cli(*argv)
            self.assertEqual(code, 0, out)
            self.assertIn("Do " if "--phase" in argv else "Demonstrate the scheduler.", out)
            self.assertNotIn("PRIVATE-WORDS-7f3", out)
            self.assertNotIn("ticket ABC-12", out)
            self.assertNotIn("Request", out)

    def test_verbatim_request_is_not_in_the_fast_judges_receipts(self):
        d = self.write_nebula([phase("a", proof=("echo proof-ran",))])
        self.write_request(d)
        worktree = self.start("a")["worktree"]
        sha = self.commit_in(worktree, "feature.py", "FEATURE = 1\n")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        fake = FakeJudge(answers={"verdict": choice({"accept": 0.8, "redo": 0.15, "stop": 0.05})},
                         defaults={"noul": noul(0.9)}).start()
        self.addCleanup(fake.stop)
        os.environ["QUASAR_JUDGE_URL"] = fake.url
        notes = Path(self.tmp.name) / "ready.txt"
        notes.write_text("READY abc\nHandoff: added feature.py.\nNotes: none\n")
        code, out = self.run_cli("judge", "demo", "a", sha, "--notes", str(notes))
        self.assertEqual(code, 0, out)
        [request] = fake.requests
        sent = json.dumps(request["body"])
        self.assertIn("Do a.", sent)                    # the receipts were sent
        self.assertIn("+FEATURE = 1", sent)
        self.assertNotIn("PRIVATE-WORDS-7f3", sent)
        self.assertNotIn("ticket ABC-12", sent)

    def test_verbatim_request_shows_under_agent_details_and_nowhere_else(self):
        d = self.write_nebula([phase("a")])
        self.write_request(d)
        sections = self.page()
        by_id = {s["id"]: s for s in sections}
        self.assertEqual([s["id"] for s in sections if "PRIVATE-WORDS-7f3" in json.dumps(s)], ["request"])
        self.assertEqual({k: by_id["request"][k] for k in ("kind", "parent", "label")},
                         {"kind": "agent", "parent": None, "label": "request"})
        self.assertEqual(by_id["request"]["parts"], ["## Request", REQUEST.strip()])
        self.assertEqual([s["id"] for s in sections][:6],
                         ["overview", "needs-you", "goal", "delivers", "decided", "request"])
        doc = view.build_doc(lambda n: quasar.nebula_page(quasar.Nebula("demo"), n), [])
        html_by_id = {s["id"]: s["html"] for s in doc["sections"]}
        self.assertIn("<h2>Request</h2>\n<blockquote>\n<p>(2026-12-02, the user) make it fasterr, "
                      "the PRIVATE-WORDS-7f3 bit matters most</p>", html_by_id["request"])
        self.assertEqual([sid for sid, text in html_by_id.items() if "PRIVATE-WORDS-7f3" in text],
                         ["request"])

    def test_verbatim_request_absent_shows_no_request_heading(self):
        self.write_nebula([phase("a")])
        sections = self.page()
        self.assertNotIn("Request", json.dumps(sections))
        self.assertNotIn("request", [s["id"] for s in sections])
        self.assertEqual(len(sections[0]["parts"]), 1)   # the title and facts only: no lead text

    def test_defect_report_is_kept_word_for_word_and_numbered_per_phase(self):
        d = self.write_nebula([phase("a"), phase("b")])
        self.start("a")
        code, out = self.run_cli("set", "demo", "a", "spec-defect", "--note", "no Makefile",
                                 "--report", self.write_defect(DEFECT_REPORT))
        self.assertEqual(code, 0, out)
        self.assertEqual((d / "defects" / "a" / "001.md").read_text(), DEFECT_REPORT)
        self.assertEqual(self.phase_state(d, "a")["status"], "spec-defect")
        self.assertEqual(self.phase_state(d, "a")["note"], "no Makefile")
        self.start("a")
        second = DEFECT_REPORT.replace("Makefile", "setup.py")
        code, out = self.run_cli("set", "demo", "a", "spec-defect", "--note", "no setup.py",
                                 "--report", self.write_defect(second))
        self.assertEqual(code, 0, out)
        self.assertEqual((d / "defects" / "a" / "002.md").read_text(), second)
        self.assertEqual((d / "defects" / "a" / "001.md").read_text(), DEFECT_REPORT)
        code, out = self.run_cli("set", "demo", "b", "spec-defect", "--report", self.write_defect("b's\n"))
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(p.name for p in (d / "defects" / "b").iterdir()), ["001.md"])
        self.assertEqual([(e["phase"], e["status"], e["note"], e["report"]) for e in self.ledger_sets(d)],
                         [("a", "spec-defect", "no Makefile", "defects/a/001.md"),
                          ("a", "spec-defect", "no setup.py", "defects/a/002.md"),
                          ("b", "spec-defect", None, "defects/b/001.md")])
        self.assertEqual(self.phase_state(d, "a")["counts"]["spec_defects"], 2)

    def test_defect_report_is_refused_with_any_other_status(self):
        d = self.write_nebula([phase("a")])
        self.start("a")
        for status in ("pending", "running"):
            code, out = self.run_cli("set", "demo", "a", status, "--report", self.write_defect(DEFECT_REPORT))
            self.assertEqual(code, 1, out)
            self.assertIn("--report is only for the spec-defect status", out)
        self.assertEqual(self.phase_state(d, "a")["status"], "running")
        self.assertFalse((d / "defects").exists())
        self.assertEqual(self.ledger_sets(d), [])

    def test_defect_report_that_cannot_be_read_changes_nothing(self):
        d = self.write_nebula([phase("a")])
        self.start("a")
        code, out = self.run_cli("set", "demo", "a", "spec-defect",
                                 "--report", str(Path(self.tmp.name) / "missing.md"))
        self.assertEqual(code, 1, out)
        self.assertIn("cannot read the spec-defect report", out)
        self.assertEqual(self.phase_state(d, "a")["status"], "running")
        self.assertFalse((d / "defects").exists())

    def test_defect_report_absent_set_behaves_as_before(self):
        d = self.write_nebula([phase("a")])
        code, out = self.run_cli("set", "demo", "a", "spec-defect", "--note", "unclear")
        self.assertEqual((code, out), (0, "ok: a -> spec-defect\n"))
        self.assertFalse((d / "defects").exists())
        [event] = self.ledger_sets(d)
        self.assertNotIn("report", event)
        self.assertEqual({k: event[k] for k in ("phase", "status", "note")},
                         {"phase": "a", "status": "spec-defect", "note": "unclear"})

    def test_defect_report_latest_is_shown_under_needs_you(self):
        self.write_nebula([phase("a"), phase("b")])
        self.run_cli("set", "demo", "a", "spec-defect", "--note", "first note",
                     "--report", self.write_defect("SPEC-DEFECT\nCriterion: old one\n", "first.md"))
        self.run_cli("set", "demo", "a", "spec-defect", "--note", "the note",
                     "--report", self.write_defect(DEFECT_REPORT))
        self.run_cli("set", "demo", "b", "spec-defect", "--note", "b has only a note")
        needs = next(s for s in self.page() if s["id"] == "needs-you")["parts"][1]
        self.assertIn("- **Phase 1: Phase a is a spec defect.** The coder reported:\n\n"
                      + textwrap.indent(DEFECT_REPORT.strip(), "  "), needs)
        self.assertNotIn("old one", needs)
        self.assertNotIn("the note", needs)
        self.assertIn("- **Phase 2: Phase b is a spec defect.** b has only a note", needs)
        doc = view.build_doc(lambda n: quasar.nebula_page(quasar.Nebula("demo"), n), [])
        html_needs = next(s["html"] for s in doc["sections"] if s["id"] == "needs-you")
        self.assertIn("Suggested fix: run <code>python3 setup.py --version</code> instead.", html_needs)


class AuditPageDataTests(Fixture):
    """The page data and section parsing stay right on edge cases real nebulas hit:
    fences with info strings, phase ids that collide with section slugs, reviews made
    stale by a spec change, defect reports from an earlier start and bad judge lines."""

    SHA = "c" * 40

    def page(self):
        return quasar.nebula_page(quasar.Nebula("demo"))["sections"]

    def needs_you(self):
        return next(s for s in self.page() if s["id"] == "needs-you")["parts"][1]

    def write_file(self, text, name):
        path = Path(self.tmp.name) / name
        path.write_text(text)
        return str(path)

    def test_audit_page_data_info_string_line_does_not_close_fence(self):
        body = "\n".join(["## Goal", "Show a nested example.", "", "```markdown", "````text",
                          "## inner", "````", "", "## Real", "This is a real section."])
        self.assertEqual([h for h, _ in quasar.section_list(body) if h], ["Goal", "Real"])
        self.assertEqual(re.findall(r"<h2>(.*?)</h2>", view.md_to_html(body)), ["Goal", "Real"])
        self.assertIn("```markdown\n````text\n## inner\n````", quasar.sections(body)["goal"])

    def test_audit_page_data_bare_longer_fence_still_closes(self):
        body = "## Goal\n````\n## inner\n`````\n\n## Real\ntext"
        self.assertEqual([h for h, _ in quasar.section_list(body) if h], ["Goal", "Real"])

    def test_audit_page_data_phase_card_ids_are_reserved_and_stable(self):
        d = self.write_nebula([phase("api"), phase("api-review")])
        md = d / "nebula.md"
        md.write_text(md.read_text() + "\n## Phase api\nA nebula-level heading that slugs to phase-api.\n")

        def layout():
            sections = self.page()
            cards = [s["id"] for s in sections
                     if s["path"] in ("Phase 1: Phase api", "Phase 2: Phase api-review")]
            parents = {s["path"]: s["parent"] for s in sections if s["parent"]}
            return cards, parents, sections

        cards, parents, before = layout()
        self.assertEqual(cards, ["phase-api", "phase-api-review"])
        self.assertEqual(next(s["id"] for s in before if s["path"] == "Phase api"), "phase-api-2")
        self.assertEqual(parents["Phase 1: Phase api › Goal"], "phase-api")
        self.assertEqual(parents["Phase 2: Phase api-review › Goal"], "phase-api-review")
        quasar.Nebula("demo").reviews_dir.mkdir()
        (d / "reviews" / "api.md").write_text(f"Verdict: pass at {self.SHA}\n\nVERDICT: PASS\n")
        cards_after, parents_after, after = layout()
        self.assertEqual(cards_after, cards)
        review = next(s for s in after if s["path"] == "Phase 1: Phase api › Review")
        self.assertEqual((review["id"], review["parent"]), ("phase-api-review-2", "phase-api"))
        del parents_after["Phase 1: Phase api › Review"]
        self.assertEqual(parents_after, parents)
        ids = [s["id"] for s in after]
        self.assertEqual(len(ids), len(set(ids)))

    def test_audit_page_data_review_hidden_after_spec_change_until_next_review(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.assertFalse(self.phase_state(d, "a").get("review_stale", False))
        report = self.write_file("VERDICT: FAIL\nBlocking: a.txt is empty\n", "review.md")
        code, out = self.run_cli("review", "demo", "a", sha, "fail", "--report", report)
        self.assertEqual(code, 0, out)
        self.assertIn("phase-a-review", [s["id"] for s in self.page()])
        kept = {p: p.read_text() for p in sorted((d / "reviews").rglob("*.md"))}
        spec = d / "phases" / "01-a.md"
        spec.write_text(spec.read_text().replace("- it works", "- it works better"))
        self.start("a")
        self.assertIs(self.phase_state(d, "a")["review_stale"], True)
        self.assertNotIn("phase-a-review", [s["id"] for s in self.page()])
        self.assertEqual({p: p.read_text() for p in sorted((d / "reviews").rglob("*.md"))}, kept)
        code, out = self.run_cli("findings", "demo", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["rounds_total"], 1)
        self.start("a")   # unchanged spec: still stale
        self.assertIs(self.phase_state(d, "a")["review_stale"], True)
        code, out = self.run_cli("review", "demo", "a", sha, "fail")   # no report written
        self.assertIs(self.phase_state(d, "a")["review_stale"], True)
        code, out = self.run_cli("review", "demo", "a", sha, "fail", "--report", report)
        self.assertEqual(code, 0, out)
        self.assertIs(self.phase_state(d, "a")["review_stale"], False)
        self.assertIn("phase-a-review", [s["id"] for s in self.page()])

    def test_audit_page_data_nebula_md_change_also_marks_review_stale(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        report = self.write_file("VERDICT: FAIL\n", "review.md")
        self.assertEqual(self.run_cli("review", "demo", "a", sha, "fail", "--report", report)[0], 0)
        md = d / "nebula.md"
        md.write_text(md.read_text().replace("Demonstrate the scheduler.", "Demonstrate it better."))
        self.start("a")
        self.assertIs(self.phase_state(d, "a")["review_stale"], True)
        self.assertNotIn("phase-a-review", [s["id"] for s in self.page()])

    def test_audit_page_data_needs_you_ignores_defect_report_from_before_start(self):
        d = self.write_nebula([phase("a")])
        self.start("a")
        code, out = self.run_cli("set", "demo", "a", "spec-defect", "--note", "old note",
                                 "--report", self.write_file(DEFECT_REPORT, "defect.md"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.phase_state(d, "a")["defect_report"], "defects/a/001.md")
        self.assertIn("Suggested fix: run `python3 setup.py --version` instead.", self.needs_you())
        self.start("a")
        self.assertNotIn("defect_report", self.phase_state(d, "a"))
        code, out = self.run_cli("set", "demo", "a", "spec-defect", "--note", "a newer note")
        self.assertEqual(code, 0, out)
        needs = self.needs_you()
        self.assertIn("- **Phase 1: Phase a is a spec defect.** a newer note", needs)
        self.assertNotIn("Suggested fix", needs)
        self.assertTrue((d / "defects" / "a" / "001.md").exists())

    def test_audit_page_data_set_without_report_drops_the_defect_report(self):
        d = self.write_nebula([phase("a")])
        self.run_cli("set", "demo", "a", "spec-defect",
                     "--report", self.write_file(DEFECT_REPORT, "defect.md"))
        self.assertEqual(self.phase_state(d, "a")["defect_report"], "defects/a/001.md")
        self.run_cli("set", "demo", "a", "spec-defect", "--note", "just a note")
        self.assertNotIn("defect_report", self.phase_state(d, "a"))
        self.assertIn("is a spec defect.** just a note", self.needs_you())

    def test_audit_page_data_state_from_before_the_key_shows_the_note(self):
        d = self.write_nebula([phase("a")])
        self.run_cli("set", "demo", "a", "spec-defect", "--note", "recorded long ago")
        (d / "defects" / "a").mkdir(parents=True)
        (d / "defects" / "a" / "001.md").write_text(DEFECT_REPORT)
        needs = self.needs_you()
        self.assertIn("- **Phase 1: Phase a is a spec defect.** recorded long ago", needs)
        self.assertNotIn("Suggested fix", needs)

    def test_audit_page_data_bad_judgement_lines_are_skipped(self):
        self.write_nebula([phase("a")])
        good_judge, good_review = judge_line(self.SHA, 0.91), review_line(self.SHA, "pass")
        later = "d" * 40
        bad = [
            "[1, 2]", '"a string"', "{not json",
            json.dumps({k: v for k, v in judge_line(later, 0.2).items() if k != "answers"}),
            json.dumps({k: v for k, v in judge_line(later, 0.2).items() if k != "error"}),
            json.dumps({**judge_line(later, 0.2), "verdict": {"redo": 0.8}}),
            json.dumps({**judge_line(later, 0.2), "verdict": None}),
            json.dumps({**judge_line(later, 0.2), "answers": {"x": "high"}}),
            json.dumps({k: v for k, v in judge_line(later, 0.2).items() if k != "model"}),
            json.dumps({k: v for k, v in judge_line(later, 0.2).items() if k != "sha"}),
            json.dumps({k: v for k, v in review_line(self.SHA, "fail").items() if k != "verdict"}),
            json.dumps({k: v for k, v in review_line(self.SHA, "fail").items() if k != "sha"}),
        ]
        neb = quasar.Nebula("demo")
        neb.judgements_dir.mkdir()
        lines = [json.dumps(good_judge), *bad, json.dumps(good_review),
                 json.dumps(judge_line(later, 0.3))[:40]]   # a judge killed mid-write
        (neb.judgements_dir / "a.jsonl").write_text("\n".join(lines) + "\n")
        section = next(s for s in self.page() if s["id"] == "phase-a-judge")
        self.assertEqual(section["parts"][1]["summary"],
                         "pass · p(accept)=0.91 · `nimble` · agrees with the reviewer (pass)")
        doc = view.build_doc(lambda n: quasar.nebula_page(neb, n), [])
        self.assertIn("phase-a-judge", [s["id"] for s in doc["sections"]])

    def test_audit_page_data_unavailable_judge_line_still_reads(self):
        self.write_nebula([phase("a")])
        neb = quasar.Nebula("demo")
        neb.judgements_dir.mkdir()
        (neb.judgements_dir / "a.jsonl").write_text(
            json.dumps(judge_line(self.SHA, 0.9, error="connection refused")) + "\n")
        section = next(s for s in self.page() if s["id"] == "phase-a-judge")
        self.assertEqual(section["parts"][1]["summary"], "judge unavailable: connection refused")


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL).stdout.strip()
    return bool(stat) and not stat.startswith("Z")



class AuditRunRecordsTests(Fixture):
    """What quasar.py records about a run is what happened: every review item is read, a
    "none" is not a blocking issue, reports can't be planted through a symlink, a failed
    defect-report write changes nothing, and a proof too long to keep fails the check."""

    def findings(self, report):
        found = quasar.review_findings(textwrap.dedent(report))
        print(f"\n{self._testMethodName}: {json.dumps(found)}", end="")
        return found

    def write(self, name, text="VERDICT: FAIL\n"):
        path = Path(self.tmp.name) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def link(self, name, target):
        path = Path(self.tmp.name) / name
        os.symlink(target, path)
        return path

    def snapshot(self, d):
        return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*"))
                if p.is_file() and "worktrees" not in p.parts}

    def test_audit_run_records_indented_list_keeps_each_item(self):
        found = self.findings("""\
            VERDICT: FAIL
            Criteria:
              - [PASS] one: fine
              - [FAIL] two: broken
                continued deeper
              - [FAIL] three: also broken
            Proof: PASS
            Blocking issues:
              - first issue
              - second issue
                with its continuation
            """)
        self.assertEqual(found["failed_criteria"],
                         ["[FAIL] two: broken continued deeper", "[FAIL] three: also broken"])
        self.assertEqual(found["blocking"], ["first issue", "second issue with its continuation"])

    def test_audit_run_records_unindented_list_keeps_each_item(self):
        found = self.findings("""\
            Criteria:
            - [FAIL] one: broken
              continued deeper
            - [PASS] two: fine
            - [FAIL] three: broken too
            Blocking issues:
            - first issue
            - second issue
            """)
        self.assertEqual(found["failed_criteria"], ["[FAIL] one: broken continued deeper",
                                                    "[FAIL] three: broken too"])
        self.assertEqual(found["blocking"], ["first issue", "second issue"])

    def test_audit_run_records_none_items_are_not_blocking_issues(self):
        def blocking(item):
            found = quasar.review_findings(f"Blocking issues:\n- {item}\n")["blocking"]
            print(f"\n- {item}  ->  blocking: {found}", end="")
            return found
        for item in ("none Catch: judgment", "None. Catch: none needed", "None.", "none",
                     "none (nothing blocks)", "NONE (x)"):
            with self.subTest(item):
                self.assertEqual(blocking(item), [])
        for item in ("none of the new tests run", "nonexistent file read in x.py",
                     "None of the docs mention the flag. Catch: a doc test"):
            with self.subTest(item):
                self.assertEqual(blocking(item), [item])

    def test_audit_run_records_start_gives_a_private_scratch_dir(self):
        d = self.write_nebula([phase("a")])
        info = self.start("a")
        scratch = Path(info["scratch"])
        print(f"\nscratch: <nebula dir>/{scratch.relative_to(d)}, "
              f"mode {oct(scratch.stat().st_mode & 0o777)}", end="")
        self.assertTrue(scratch.is_absolute())
        self.assertEqual(scratch, d / "scratch")
        self.assertTrue(scratch.is_dir())
        self.assertEqual(scratch.stat().st_mode & 0o777, 0o700)

    def test_audit_run_records_symlinked_report_is_refused(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        planted = self.write("elsewhere/planted.md", "VERDICT: PASS\nBlocking issues:\n- none\n")
        link = str(self.link("report.md", planted))
        before = self.snapshot(d)
        for argv in (["review", "demo", "a", sha, "fail", "--report", link],
                     ["set", "demo", "a", "spec-defect", "--report", link],
                     ["judge", "demo", "a", sha, "--notes", link]):
            with self.subTest(argv[0]):
                code, out = self.run_cli(*argv)
                print(f"\n$ quasar.py {argv[0]} ... <symlink> -> exit {code}: "
                      f"{out.strip().replace(str(self.tmp.name), '<tmp>')}", end="")
                self.assertEqual(code, 1, out)
                self.assertIn("is a symlink", out)
        self.assertEqual(self.snapshot(d), before)

    def test_audit_run_records_symlinked_directory_in_report_path_is_allowed(self):
        d = self.write_nebula([phase("a")])
        sha = self.commit_in(self.start("a")["worktree"], "a.txt")
        self.write("real/review.md", "VERDICT: FAIL\n")
        self.write("real/defect.md", "SPEC-DEFECT\n")
        via = self.link("linked-dir", Path(self.tmp.name) / "real")
        code, out = self.run_cli("review", "demo", "a", sha, "fail", "--report", str(via / "review.md"))
        self.assertEqual(code, 0, out)
        self.assertEqual((d / "reviews" / "a.md").read_text(), f"Verdict: fail at {sha}\n\nVERDICT: FAIL\n")
        code, out = self.run_cli("set", "demo", "a", "spec-defect", "--report", str(via / "defect.md"))
        self.assertEqual(code, 0, out)
        self.assertEqual((d / "defects" / "a" / "001.md").read_text(), "SPEC-DEFECT\n")

    def test_audit_run_records_failed_defect_write_leaves_state_unchanged(self):
        d = self.write_nebula([phase("a")])
        self.start("a")
        (d / "defects").mkdir()
        (d / "defects" / "a").write_text("a file where the folder should be\n")
        before = (d / "state.json").read_bytes()
        code, out = self.run_cli("set", "demo", "a", "spec-defect", "--note", "unclear",
                                 "--report", str(self.write("defect.md", "SPEC-DEFECT\n")))
        print(f"\n$ quasar.py set ... --report (defects/a is a file) -> exit {code}", end="")
        self.assertEqual(code, 1, out)
        self.assertIn("cannot keep the spec-defect report", out)
        self.assertEqual((d / "state.json").read_bytes(), before)
        self.assertEqual(self.phase_state(d, "a")["status"], "running")

    def test_audit_run_records_proof_over_the_line_cap_fails_check(self):
        cap = quasar.PROOF_KEEP_LINES
        d = self.write_nebula([phase("a", proof=(f"seq 1 {cap + 1}",)),
                               phase("b", proof=(f"seq 1 {cap}",))])
        self.commit_in(self.start("a")["worktree"], "a.txt")
        code, out = self.run_cli("check", "demo", "a")
        print("\n$ quasar.py check demo a  (proof prints 201 lines)\n"
              + "\n".join(line for line in out.splitlines() if "[proof]" in line), end="")
        self.assertEqual(code, 1, out)
        self.assertIn(f"FAIL [proof] seq 1 {cap + 1} printed {cap + 1} lines, more than the {cap}", out)
        self.assertIn("filter the output in the proof command", out)
        self.assertNotIn("checked_sha", self.phase_state(d, "a"))
        self.assertFalse((d / "proofs" / "a.md").exists())
        self.commit_in(self.start("b")["worktree"], "b.txt")
        code, out = self.run_cli("check", "demo", "b")
        self.assertEqual(code, 0, out)
        proof = (d / "proofs" / "b.md").read_text()
        self.assertIn(f"\n{cap}\n````", proof)
        self.assertNotIn("more lines", proof)


if __name__ == "__main__":
    unittest.main()
