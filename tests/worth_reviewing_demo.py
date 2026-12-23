#!/usr/bin/env python3
"""Show `## Decisions worth reviewing` at work on a sample nebula in a temporary quasar
home: the page's section order, and what `validate` says of a good and two bad sections."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from quasar_core import nebula_store  # noqa: E402
from quasar_core import review_doc  # noqa: E402

NEBULA = """\
---
title: Sample
---
## Request
> (2026-12-01, the user) make the log quieter

## Goal
A quieter log.

## Decisions worth reviewing
{entries}
## Decisions
- 2026-12-01: Each choice above, for the reason given there.
"""
PHASE = """\
---
id: quiet
title: Quieter log
proof:
  - ls
---
## Goal
Log less.

## Context
None.

## Contracts
None.

## Done when
- The log is shorter.

## Out of scope
Nothing.
"""
ENTRY = """\
- **{name}**
  - Assumed: warnings stay in the log.
  - Why: people act on them.
  - Instead: log errors only.
  - To reverse: one line now, a small change after the run.
"""


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "repo"
        repo.mkdir()
        os.environ["QUASAR_HOME"] = str(repo.parent / "home")
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        neb = nebula_store.Nebula("sample", repo)
        neb.phases_dir.mkdir(parents=True)
        (neb.phases_dir / "01-quiet.md").write_text(PHASE)
        good = ENTRY.format(name="Keep warnings")
        samples = {
            "a good section": good,
            "an entry without its 'Why:' line": good.replace("  - Why: people act on them.\n", ""),
            "six entries": "".join(ENTRY.format(name=f"Choice {n}") for n in range(1, 7)),
        }
        for title, entries in samples.items():
            (neb.dir / "nebula.md").write_text(NEBULA.format(entries=entries))
            if entries == good:
                print("Page sections, in order:")
                print("".join(f"  {s['id']}\n" for s in review_doc.nebula_page(neb)["sections"]))
            print(f"validate, {title}:", flush=True)
            run = subprocess.run([sys.executable, str(ROOT / "scripts" / "quasar.py"), "validate", "sample"],
                                 cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
            print("".join(f"  {line}\n" for line in run.stdout.splitlines()) + f"  exit {run.returncode}\n")


if __name__ == "__main__":
    main()
