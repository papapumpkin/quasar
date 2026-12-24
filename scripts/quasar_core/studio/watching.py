"""The loop of the server's threads that look at the projects again and again."""

from __future__ import annotations

import threading


def watch(look, stopping: threading.Event, every: float, log) -> None:
    """Call `look` every so many seconds until `stopping` is set. An error nobody expected ends
    only its own round. The log gets its kind, because its text may hold paths or content, and
    gets it once for as long as every round fails the same way."""
    failing = None
    while not stopping.wait(every):
        try:
            look()
        except Exception as e:
            if type(e) is not failing:
                log(f"{look.__qualname__} failed: {type(e).__name__}")
            failing = type(e)
        else:
            failing = None
