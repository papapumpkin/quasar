"""A run of the retry-policy nebula made with quasar's real commands and no agent, for Studio's
tests, demo and pictures."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

NAME = "retry-policy"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "studio"
QUASAR = Path(__file__).resolve().parent.parent / "scripts" / "quasar.py"
FILES = {"classify": "classify.sh", "backoff": "upload.sh", "recovery": "recovery.md"}
PASSED = {
    "classify": "VERDICT: PASS\nCriteria:\n- [PASS] D1 Only 429 and 5xx answer retry: classify.sh:4\nProof: PASS: it prints retry, then stop\n"
                "Blocking issues:\n- none\nSuggestions:\n- none\n",
    "backoff": "VERDICT: PASS\nCriteria:\n- [PASS] D1 `sh upload.sh 429` and `sh upload.sh 500` print three attempts: upload.sh:4\n"
               "- [PASS] D2 `sh upload.sh 404` prints one attempt: upload.sh:5\nProof: PASS: three attempts\n"
               "Blocking issues:\n- none\nSuggestions:\n- none\n",
    "recovery": "VERDICT: PASS\nCriteria:\n- [PASS] D1 It says how to read the last status and when to try again: recovery.md\n"
                "Proof: PASS: it prints the section\nBlocking issues:\n- none\nSuggestions:\n- none\n",
}
FAILED = """\
VERDICT: FAIL
Criteria:
- [FAIL] D1 HTTP 429 gets a fourth attempt: expected 3 attempts, observed 4
  with `sh upload.sh 429`. Catch: a check that counts the attempts for 429
- [PASS] D2 `sh upload.sh 404` prints one attempt: upload.sh:6
Proof: PASS: it shows three attempts for 500
Blocking issues:
- none
Suggestions:
- none
"""


def commands(repo: Path):
    """Make a repository ready for runs; what runs quasar's commands in it, for `Run`."""
    for argv in (["config", "user.name", "Studio test"], ["config", "user.email", "studio@example.com"],
                 ["config", "maintenance.auto", "false"], ["commit", "-q", "--allow-empty", "-m", "Begin"]):
        subprocess.run(["git", *argv], cwd=repo, check=True, stdin=subprocess.DEVNULL)

    def cli(*argv: str) -> tuple[int, str]:
        done = subprocess.run([sys.executable, str(QUASAR), *argv], cwd=repo, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)
        return done.returncode, done.stdout + done.stderr
    return cli


class Run:
    """`cli(*argv)` runs a quasar command in the repository and gives (exit status, output)."""

    def __init__(self, cli, name: str = NAME):
        self.cli, self.name = cli, name
        self.worktrees: dict[str, Path] = {}

    def command(self, name: str, *argv: str, code: int = 0) -> str:
        got, out = self.cli(name, self.name, *argv)
        if got != code:
            raise AssertionError(f"quasar {name} {' '.join(argv)} exited {got}: {out}")
        return out

    def start(self, phase: str) -> None:
        self.worktrees[phase] = Path(json.loads(self.command("start", phase))["worktree"])

    def git(self, phase: str, *argv: str) -> str:
        return subprocess.run(["git", *argv], cwd=self.worktrees[phase], check=True, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL).stdout.strip()

    def commit(self, phase: str, source: str | None = None) -> str:
        """Commit a phase's file, copied from the fixture `source`; the commit."""
        source = source or {"backoff": "upload-fixed.sh"}.get(phase, FILES[phase])
        shutil.copyfile(FIXTURES / source, self.worktrees[phase] / FILES[phase])
        self.git(phase, "add", ".")
        self.git(phase, "commit", "-qm", f"Write {FILES[phase]}")
        return self.git(phase, "rev-parse", "HEAD")

    def review(self, phase: str, sha: str, verdict: str, report: str | None) -> None:
        if report is None:
            self.command("review", phase, sha, verdict)
            return
        with tempfile.NamedTemporaryFile("w", suffix=".md") as f:
            f.write(report)
            f.flush()
            self.command("review", phase, sha, verdict, "--report", f.name)

    def pass_phase(self, phase: str) -> str:
        self.start(phase)
        sha = self.commit(phase)
        self.command("check", phase)
        self.review(phase, sha, "pass", PASSED[phase])
        self.command("land", phase, sha)
        return sha
