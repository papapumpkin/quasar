#!/usr/bin/env python3
"""Show $QUASAR_PHASE_START reaching checks and proof in both runtimes, on a made-up repository.

Builds a temporary git repository and QUASAR_HOME, runs one phase through `quasar check`
in the default runtime and one through the sandbox path (with the executing fake guest
from tests/test_sbx.py), and removes it all. Each phase has a check that fails when the
phase changes frozen.txt, and a check and proof that compare data.txt's line count in a
temporary worktree of the start with the count on HEAD. Output shows the folder as $DEMO.

Run: python3 tests/phase_start_demo.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sbx  # noqa: E402  (puts scripts/ on sys.path)
import quasar  # noqa: E402
import sbx_pilot  # noqa: E402
import sbx_session  # noqa: E402

FROZEN = 'git diff --quiet "$QUASAR_PHASE_START" HEAD -- frozen.txt'
COMPARE = "sh compare.sh"
# The measurement, committed before the phase: data.txt's line count at the start and on HEAD.
COMPARE_SH = """set -e
d=$(mktemp -d)
git worktree add -q --detach "$d/start" "$QUASAR_PHASE_START"
before=$(grep -c "" "$d/start/data.txt")
git worktree remove --force "$d/start"
rmdir "$d"
after=$(grep -c "" data.txt)
echo "data.txt lines: $before at start, $after on HEAD"
test "$after" -gt "$before"
"""
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "Demo", "GIT_AUTHOR_EMAIL": "demo@example.com",
           "GIT_COMMITTER_NAME": "Demo", "GIT_COMMITTER_EMAIL": "demo@example.com"}


def item(command):
    return "  - '" + command.replace("'", "''") + "'"


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                          stdin=subprocess.DEVNULL).stdout.strip()


def commit(directory, name, content, message):
    Path(directory, name).write_text(content)
    git("add", name, cwd=directory)
    git("commit", "-qm", message, cwd=directory)


class Demo:
    def __init__(self, base):
        self.base = base

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = quasar.main(list(argv))
            except quasar.QuasarError as error:
                print(f"error: {error}")
                code = 1
        return code, out.getvalue()

    def show(self, *argv):
        print("$ quasar " + " ".join(argv))
        code, output = self.cli(*argv)
        for line in output.splitlines():
            if not line.startswith("proof: "):
                print("  " + line.replace(str(self.base), "$DEMO"))
        print(f"  [exit {code}]")
        return code

    def nebula(self, name, proof, labels):
        code, out = self.cli("dir", name)
        directory = Path(out.strip())
        (directory / "nebula.md").write_text(f"---\ntitle: {name}\n---\n## Goal\nGuard frozen.txt.\n")
        (directory / "phases" / "01-guard.md").write_text("\n".join([
            "---", "id: guard", "title: Guard", "depends_on: []", "checks:", item(FROZEN), item(COMPARE),
            *(["proof_labels: [fixture-scenario]"] if labels else []), "proof:", item(proof), "---",
            "## Goal", "Grow data.txt.", "", "## Done when", "- it works", ""]))
        return quasar.Nebula(name)

    def proof_rows(self, neb):
        blocks = (neb.proofs_dir / "guard.md").read_text().split("````text\n")[1:]
        rows = [row for block in blocks for row in block.split("````", 1)[0].splitlines()]
        print("  proof output kept: " + " | ".join(rows))

    def start_line(self, neb, head):
        start = neb.load_state()["phases"]["guard"]["start_sha"]
        count = len(git("rev-list", f"{start}..{head}", cwd=self.base / "repo").split())
        print(f"  QUASAR_PHASE_START differs from HEAD: {start != head} "
              f"(start {start[:10]}, HEAD {head[:10]}, {count} commit(s) after the start)")


def default_runtime(demo, repo):
    print("== 1. Default runtime: commands run in a clean checkout on the host\n")
    neb = demo.nebula("plain", COMPARE, labels=False)
    with mock.patch.dict(os.environ, {"QUASAR_CODER_RUNTIME": "trusted"}):
        worktree = json.loads(demo.cli("start", "plain", "guard")[1])["worktree"]
        print("-- the phase changes only notes.txt")
        commit(worktree, "notes.txt", "notes\n", "add notes")
        ok = demo.show("check", "plain", "guard") == quasar.EXIT_FAIL
        print("\n-- the phase adds a line to data.txt")
        commit(worktree, "data.txt", "one\ntwo\n", "grow data")
        ok &= demo.show("check", "plain", "guard") == 0
        demo.start_line(neb, git("rev-parse", "HEAD", cwd=worktree))
        demo.proof_rows(neb)
        print("\n-- the phase also edits frozen.txt")
        commit(worktree, "frozen.txt", "thawed\n", "edit frozen")
        ok &= demo.show("check", "plain", "guard") == quasar.EXIT_FAIL
    print()
    return ok


def sandbox_runtime(demo, repo):
    print("== 2. Sandbox runtime: commands run in a fresh verifier guest (executing fake)\n")
    neb = demo.nebula("boxed", COMPARE + " && echo fixture-scenario pass", labels=True)
    transport = test_sbx.ExecutingTransport(demo.base / "guests")
    with mock.patch.dict(os.environ, {"QUASAR_CODER_RUNTIME": "sbx"}), \
            mock.patch.object(sbx_pilot, "open_runtime", return_value=transport):
        demo.cli("start", "boxed", "guard")
        coder = transport.root / neb.load_state()["phases"]["guard"]["sbx_guest"]["name"] / "work"

        def submit():
            return sbx_session.model_request(neb, "guard", "submit_candidate", {})["candidate"]

        print("-- the coder changes only notes.txt and submits")
        (coder / "notes.txt").write_text("notes\n")
        submit()
        ok = demo.show("check", "boxed", "guard") == quasar.EXIT_FAIL
        print("\n-- the coder adds a line to data.txt and submits")
        (coder / "data.txt").write_text("one\ntwo\n")
        head = submit()
        ok &= demo.show("check", "boxed", "guard") == 0
        demo.start_line(neb, head)
        verifier = next(name for kind, name, *rest in reversed(transport.history)
                        if kind == "execute" and "git unpack-objects" in rest[0])
        held = transport.guest_git(verifier, "rev-list", "--all").split()
        print(f"  verifier guest holds {len(held)} commits (the start and every commit after it), "
              f"refs: {len(transport.guest_git(verifier, 'for-each-ref').splitlines())}")
        demo.proof_rows(neb)
        print("\n-- the coder also edits frozen.txt and submits")
        (coder / "frozen.txt").write_text("thawed\n")
        submit()
        ok &= demo.show("check", "boxed", "guard") == quasar.EXIT_FAIL
    print()
    return ok


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        repo = base / "repo"
        repo.mkdir()
        environment = {**GIT_ENV, "QUASAR_HOME": str(base / "home"), "CLAUDE_CONFIG_DIR": str(base / "claude")}
        previous = os.getcwd()
        with mock.patch.dict(os.environ, environment):
            git("init", "-q", "-b", "main", cwd=repo)
            commit(repo, "README.md", "demo\n", "init")
            (repo / "frozen.txt").write_text("frozen\n")
            (repo / "compare.sh").write_text(COMPARE_SH)
            git("add", "compare.sh", cwd=repo)
            commit(repo, "data.txt", "one\n", "the measurement and its guard")
            os.chdir(repo)
            try:
                demo = Demo(base)
                results = [default_runtime(demo, repo), sandbox_runtime(demo, repo)]
            finally:
                os.chdir(previous)
    print("all as expected" if all(results) else "UNEXPECTED exit status above")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
