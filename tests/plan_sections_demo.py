"""Demo of a phase's `## Deliverables` list and of the planner asking the person a
question with `quasar.py comments --ask`, on a made-up nebula.

Builds a git repository and a QUASAR_HOME inside the folder given as the first
argument, validates a phase with a good and then a bad Deliverables list, prints
the parsed items, asks one question on the phase's Done when (and shows a quote
the page doesn't show being refused), and prints `quasar.py comments`. Exits 0
when every step behaves as expected, 1 otherwise.

Run: python3 tests/plan_sections_demo.py <empty folder>
"""

import os
import shlex
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import quasar  # noqa: E402

NEBULA = """\
---
title: Export a report
checks:
  - test -f README.md
---
## Goal
Let people export their report as CSV.
"""

PHASE = """\
---
id: export
title: Export the report as CSV
depends_on: []
proof:
  - ls
---
## Goal
People can download their report as a CSV file.

## Context
The report page is built in `report.py`.

## Contracts
None.

## Deliverables
{deliverables}

## Done when
- The report page has an **Export CSV** button that downloads the `report.csv` file.

## Out of scope
PDF export.
"""

GOOD = """\
- New: An Export CSV button on the report page
- Changed: The report page's toolbar has one more button
- You'll notice: Saved report links open with the toolbar wider than before"""

BAD = """\
Everything you get:
- New: An Export CSV button on the report page
- Added: A download icon
- Removed:"""


class Demo:
    def __init__(self, base: Path):
        self.base = base
        self.repo = base / "repo"
        self.env = {**os.environ, "QUASAR_HOME": str(base / "home")}
        self.failures = []

    def shown(self, text: str) -> str:
        for path in sorted({str(self.base.resolve()), str(self.base)}, key=len, reverse=True):
            text = text.replace(path, "<tmp>")
        return text

    def run(self, *argv):
        proc = subprocess.run([sys.executable, str(SCRIPTS / "quasar.py"), *argv], cwd=self.repo,
                              env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        out = (proc.stdout + proc.stderr).rstrip()
        print(f"$ quasar.py {shlex.join(argv)}")
        print(self.shown(out) or "(no output)")
        print(f"exit {proc.returncode}\n")
        return proc.returncode, out

    def expect(self, what: str, ok: bool):
        print(f"{'PASS' if ok else 'FAIL'} {what}\n")
        if not ok:
            self.failures.append(what)

    def main(self) -> int:
        self.repo.mkdir(parents=True)
        for argv in (["init", "-q", "-b", "main"], ["config", "user.email", "demo@example.com"],
                     ["config", "user.name", "Demo"]):
            subprocess.run(["git", *argv], cwd=self.repo, check=True)
        (self.repo / "README.md").write_text("demo\n")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=self.repo, check=True)

        code, out = self.run("dir", "export-report")
        folder = Path(out.strip())
        (folder / "nebula.md").write_text(NEBULA)
        phase_file = folder / "phases" / "01-export.md"

        print("== A good Deliverables list ==\n")
        phase_file.write_text(PHASE.format(deliverables=GOOD))
        code, out = self.run("validate", "export-report")
        self.expect("the good list validates", code == 0 and "Deliverables" not in out)
        items = quasar.deliverables(phase_file.read_text())
        print("deliverables() returns:")
        for kind, text in items:
            print(f"  ({kind!r}, {text!r})")
        print()
        self.expect("deliverables() returns the three items in order",
                    [kind for kind, _ in items] == ["New", "Changed", "You'll notice"])

        print("== A bad Deliverables list ==\n")
        phase_file.write_text(PHASE.format(deliverables=BAD))
        code, out = self.run("validate", "export-report")
        self.expect("the bad list is refused: an unknown kind and an empty item are errors, prose a warning",
                    code == 1 and "'- Added: A download icon' needs a kind" in out
                    and "'- Removed:' has no text after the colon" in out
                    and "'Everything you get:' is not a '- Kind: text' item" in out)
        items = quasar.deliverables(phase_file.read_text())
        print(f"deliverables() keeps only the valid item: {items!r}\n")
        self.expect("deliverables() leaves the bad lines out",
                    items == [("New", "An Export CSV button on the report page")])

        print("== The planner asks instead of guessing ==\n")
        phase_file.write_text(PHASE.format(deliverables=GOOD))
        code, out = self.run("comments", "export-report", "--ask", "phase-export-done-when",
                             "downloads the report.csv file",
                             "Should the file name include the date, like report-2026-12-07.csv?")
        self.expect("--ask stores the question and prints its id", code == 0 and out == "c1")
        code, out = self.run("comments", "export-report", "--ask", "phase-export-done-when",
                             "downloads the `report.csv` file", "Markdown source, not page text?")
        self.expect("a quote the page doesn't show is refused", code == 1 and "is not in the text" in out)
        code, out = self.run("comments", "export-report")
        self.expect("quasar comments shows the open question from the agent",
                    code == 0 and "c1  open  Phase 1: Export the report as CSV › Done when" in out
                    and "agent (" in out and "c2" not in out)

        print("all steps behaved as expected" if not self.failures
              else "failed: " + "; ".join(self.failures))
        return 0 if not self.failures else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: plan_sections_demo.py <empty folder>")
    sys.exit(Demo(Path(sys.argv[1])).main())
