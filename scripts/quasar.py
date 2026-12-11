#!/usr/bin/env python3
"""Quasar's command line, `quasar.py --help`: a thin entry script over quasar_core.cli."""

import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from quasar_core import cli  # noqa: E402

if __name__ == "__main__":
    cli.install_signal_handlers()
    sys.exit(cli.main())
