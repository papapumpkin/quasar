"""The loop of the server's threads that look at the projects again and again."""

from __future__ import annotations

import threading


def watch(look, stopping: threading.Event, every: float, log) -> None:
    """Call `look` every so many seconds until `stopping` is set. An error nobody expected ends
    only its own round; the log gets its kind, because its text may hold paths or content."""
    while not stopping.wait(every):
        try:
            look()
        except Exception as e:
            log(f"{look.__qualname__} failed: {type(e).__name__}")
