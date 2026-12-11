#!/usr/bin/env python3
"""Quasar's PreToolUse hook for Bash: a thin entry script over quasar_core.guard."""

import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from quasar_core import guard  # noqa: E402

if __name__ == "__main__":
    sys.exit(guard.main())
