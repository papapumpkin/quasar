"""Constants, exit statuses and the error type that every quasar module shares.

Also `program_command`, the argv that starts a module of this package as a program:
a module inside a package can't be run by its file path."""

from __future__ import annotations

import re
import sys
from pathlib import Path


STATUSES = ("pending", "running", "spec-defect", "passed")
PR_MODES = ("stacked", "single", "none")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"   # as Rex writes it, inside a larger pattern
AUDITS = "audits"  # the folder beside a repository's nebulas that holds its audits
EXPERIMENTS = "experiments"  # the folder beside a repository's nebulas that holds its experiments
RESERVED = (AUDITS, EXPERIMENTS)  # folder names that are never nebulas
EXIT_FAIL = 1      # checks failed / validation failed / generic error
EXIT_BEHIND = 3    # phase branch must be rebased onto the nebula branch
EXIT_REVIEW = 4    # the commit to land needs a new review
EXIT_CAP = 5       # the phase has failed review REVIEW_CAP times
REVIEW_CAP = 5     # failed reviews per phase before the scheduler steps in
COUNTS = ("checks", "failed_reviews", "rebases", "spec_defects")
ROUND_FILE = re.compile(r"^\d{3}\.md$")   # reviews/<phase>/<NNN>.md and defects/<phase>/<NNN>.md
# proofs/<phase>/<CHECK_PROOFS>/<NNN>.md keeps the proof of every successful check, apart from
# the restart archives proofs/<phase>/<NNN>.md, which are named by restart index.
CHECK_PROOFS = "checks"
DEFAULT_TIMEOUT = 600    # seconds allowed for each setup, check or proof command
PROOF_KEEP_LINES = 200   # most output lines a proof command may print
PROOF_PR_LINES = 60      # output lines shown per proof command in a PR body
SCRIPTS_DIR = Path(__file__).resolve().parent.parent  # the folder holding quasar_core and the entry scripts
ENTRY_SCRIPT = SCRIPTS_DIR / "quasar.py"  # what users, agents and the detached viewer run
# Starts a quasar_core module as a program: the folder argument replaces the working
# directory's import path entry before anything is imported, so the child imports
# nothing planted where it runs.
PROGRAM_BOOTSTRAP = ("import sys; sys.path[0] = sys.argv.pop(1); import runpy; "
                     "runpy.run_module(sys.argv.pop(1), run_name='__main__', alter_sys=True)")


class QuasarError(Exception):
    pass


def error_text(error):
    """The error's message, then any detail from the failed command, then any notes
    added to it, such as a failed guest removal."""
    detail = getattr(error, "detail", None)
    message = f"{error} (sbx: {detail})" if detail else str(error)
    return "; ".join([message, *getattr(error, "__notes__", [])])


def program_command(module: str, *args: str) -> list[str]:
    """The argv that runs quasar_core.<module> as `__main__` with `args`."""
    return [sys.executable, "-c", PROGRAM_BOOTSTRAP, str(SCRIPTS_DIR), f"quasar_core.{module}", *args]
