#!/usr/bin/env python3
"""Quasar's command line, `quasar.py --help`: a thin entry script over quasar_core.quasar."""

import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from quasar_core import quasar  # noqa: E402

if __name__ == "__main__":
    quasar.install_signal_handlers()
    sys.exit(quasar.main())
