"""Tests for tests/fake_claude.py's two ways to answer a call: as a script of its
own, and through the compiled client tests/run.py builds, answered by a server in
the test worker. Run: python3 tests/run.py -v test_fake_claude
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_claude  # noqa: E402

SCRIPT = Path(fake_claude.__file__).resolve()


class ExecutableTests(unittest.TestCase):

    def test_without_a_compiled_client_it_is_the_script(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("QUASAR_TEST_FAKE_CLAUDE", None)
            self.assertEqual(Path(fake_claude.executable()), SCRIPT)


class ClientTests(unittest.TestCase):
    """The compiled client, where tests/run.py built one (it needs a C compiler)."""

    def setUp(self):
        self.client = os.environ.get("QUASAR_TEST_FAKE_CLAUDE")
        if not self.client:
            self.skipTest("tests/run.py built no fake claude client")
        self.assertEqual(fake_claude.executable(), self.client)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def call(self, exe, argv, stdin, cwd, **env):
        """Run exe in cwd; (status, stdout, stderr, the FAKE_CLAUDE_LOG entries), with
        cwd written as <cwd> so calls made in different folders compare equal."""
        log = self.tmp / f"log-{len(list(self.tmp.glob('log-*')))}.jsonl"
        env = {**os.environ, "FAKE_CLAUDE_LOG": str(log), **env}
        p = subprocess.run([str(exe), *argv], input=stdin, cwd=cwd, env=env, capture_output=True,
                           text=True, timeout=30)
        entries = log.read_text() if log.exists() else ""
        real = os.path.realpath(cwd)
        return tuple(text.replace(real, "<cwd>") for text in (str(p.returncode), p.stdout, p.stderr, entries))

    def folder(self, repo):
        d = Path(tempfile.mkdtemp(dir=self.tmp))
        (d / ".claude" / "skills" / "tidy").mkdir(parents=True)
        (d / ".claude" / "skills" / "tidy" / "SKILL.md").write_text("Keep it tidy.\n")
        (d / "README.md").write_text("Hello.\n")
        if repo:
            git = ["git", "-C", str(d), "-c", "user.name=Fake Author", "-c", "user.email=fake@example.com"]
            for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "start"]):
                subprocess.run(git + args, check=True, capture_output=True, stdin=subprocess.DEVNULL,
                               env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        return d

    def assertSameAnswer(self, argv, stdin, repo=False, **env):
        script = self.call(SCRIPT, argv, stdin, self.folder(repo), **env)
        client = self.call(self.client, argv, stdin, self.folder(repo), **env)
        self.assertEqual(client, script)
        return script

    def test_the_client_answers_as_the_script_does(self):
        schema = {"type": "object", "properties": {"atoms": {"type": "array"}}}
        cases = [
            (["-p", "--system-prompt", "<skill>\n1. Rinse first.\n</skill>"], "What is the rule number 1?", {}),
            (["-p", "--json-schema", json.dumps(schema)], "   1 | Rinse first.\n   2 | Dry after.\n", {}),
            (["-p"], "hello", {"FAKE_CLAUDE_MODE": "exit"}),
            (["-p"], "hello", {"FAKE_CLAUDE_MODE": "garbage"}),
        ]
        for argv, stdin, env in cases:
            with self.subTest(argv=argv, env=env):
                self.assertSameAnswer(argv, stdin, **env)

    def test_a_task_run_sees_the_same_folder_through_the_client(self):
        argv = ["-p", "--output-format", "stream-json"]
        for repo in (False, True):
            with self.subTest(repo=repo):
                status, out, _, log = self.assertSameAnswer(argv, "Write the notes to `notes.md`.", repo=repo)
                [entry] = [json.loads(line) for line in log.splitlines()]
                self.assertEqual((status, entry["cwd_in_git"], entry["cwd_is_temp"]), ("0", repo, True))
                self.assertEqual(entry["git_author"], "Fake Author <fake@example.com>" if repo else "")
                self.assertIn(".claude/skills/tidy/SKILL.md", entry["cwd_files"])
                self.assertIn('"file_path": "<cwd>/notes.md"', out)

    def test_the_client_exits_when_the_server_closes_the_connection(self):
        path = str(self.tmp / "s.sock")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(path)
        listener.listen(1)

        def read_then_close():
            conn, _ = listener.accept()
            with conn:
                size = int.from_bytes(fake_claude._recv(conn, 4), sys.byteorder)
                fake_claude._recv(conn, size)

        server = threading.Thread(target=read_then_close)
        server.start()
        p = subprocess.run([self.client, "-p"], input="hello", capture_output=True, text=True, timeout=30,
                           env={**os.environ, "FAKE_CLAUDE_SOCKET": path})
        server.join()
        self.assertEqual((p.returncode, p.stdout), (98, ""))
        self.assertIn("no reply", p.stderr)

    def test_without_a_socket_the_client_runs_the_script(self):
        env = {k: v for k, v in os.environ.items() if k != "FAKE_CLAUDE_SOCKET"}
        p = subprocess.run([self.client, "-p"], input="hello", capture_output=True, text=True, timeout=30,
                           env=env)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, json.dumps(
            {"type": "result", "result": "[without skill] hello", "is_error": False,
             "total_cost_usd": fake_claude.COST})))


if __name__ == "__main__":
    unittest.main()
