"""The loop of the server's threads that look at the projects again and again."""

from __future__ import annotations

import threading

from quasar_core import studio


def watch(look, stopping: threading.Event, every: float, log) -> None:
    """Call `look` every so many seconds until `stopping` is set. An error nobody expected ends
    only its own round, and so does git that takes too long. The log gets its kind, because its text may hold paths or content, and
    gets it once for as long as every round fails the same way."""
    failing = None
    while not stopping.wait(every):
        try:
            with studio.git_limit():
                look()
        except Exception as e:
            if type(e) is not failing:
                log(f"{look.__qualname__} failed: {type(e).__name__}")
            failing = type(e)
        else:
            failing = None
