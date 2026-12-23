"""The one form Studio keeps times in: UTC to the second, such as 2026-12-01T10:00:00Z.
Two of them compare as text."""

from __future__ import annotations

import re
import time

UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.A)


def utc(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def is_utc(value) -> bool:
    return isinstance(value, str) and UTC.fullmatch(value) is not None
