---
title: Lint demo
base: main
checks:
  - python3 -m unittest discover tests 2>&1 | tail -3
  - '! grep -rqF "import pdb; pdb.set_trace()" src'
---
## Goal

Show every rule of the check and proof linter firing once. The first nebula check
hides the suite's status behind `tail`; the second is negated, which is fine for a
nebula-level guard.
