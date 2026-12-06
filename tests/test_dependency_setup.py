"""Exercise the host dependency commands with an isolated PATH."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


QUASAR = Path(__file__).resolve().parents[1] / "scripts" / "quasar.py"


class DependencySetupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = {"PATH": str(self.bin), "HOME": str(self.root)}

    def tool(self, name, version_arg, *, exit_code=0):
        executable = self.bin / name
        executable.write_text(
            f'#!/bin/sh\n[ "$1" = "{version_arg}" ] || exit 2\nexit {exit_code}\n',
            encoding="utf-8",
        )
        executable.chmod(0o755)

    def preflight(self, command="dependency-preflight", *, runtime=None):
        env = dict(self.env)
        if runtime is not None:
            env["QUASAR_CODER_RUNTIME"] = runtime
        return subprocess.run(
            [sys.executable, str(QUASAR), command],
            cwd=self.root, env=env, capture_output=True, text=True,
            stdin=subprocess.DEVNULL, timeout=20,
        )

    def test_trusted_setup_without_sbx_or_optional_gh(self):
        self.tool("git", "--version")
        for runtime in (None, "trusted"):
            with self.subTest(runtime=runtime):
                result = self.preflight(runtime=runtime)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Quasar coder runtime: trusted", result.stdout)
                self.assertIn("git: OK", result.stdout)
                self.assertIn("gh: optional (missing from PATH)", result.stdout)
                self.assertNotIn("sbx", result.stdout)

    def test_isolated_setup_reports_missing_sbx_at_both_entry_points(self):
        self.tool("git", "--version")
        for command in ("dependency-preflight", "codex-preflight"):
            with self.subTest(command=command):
                result = self.preflight(command, runtime="sbx")
                self.assertEqual(result.returncode, 1)
                self.assertIn("sbx: FAIL (missing from PATH)", result.stdout)
                self.assertIn("Install Docker Sandboxes", result.stdout)
                self.assertIn("sbx login", result.stdout)

    def test_isolated_setup_with_working_tools(self):
        self.tool("git", "--version")
        self.tool("gh", "--version")
        self.tool("sbx", "version")
        result = self.preflight(runtime="sbx")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("gh: available", result.stdout)
        self.assertIn("sbx: OK", result.stdout)

    def test_isolated_setup_rejects_unusable_sbx(self):
        self.tool("git", "--version")
        self.tool("sbx", "version", exit_code=1)
        result = self.preflight(runtime="sbx")
        self.assertEqual(result.returncode, 1)
        self.assertIn("sbx: FAIL (sbx version failed)", result.stdout)

    def test_missing_git_is_required(self):
        result = self.preflight()
        self.assertEqual(result.returncode, 1)
        self.assertIn("git: FAIL (missing from PATH)", result.stdout)
        self.assertIn("Install Git", result.stdout)

    def test_invalid_runtime_fails(self):
        result = self.preflight(runtime="isolated")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Set QUASAR_CODER_RUNTIME to trusted or sbx.", result.stderr)
