"""The person's preferences in `$QUASAR_HOME/studio/prefs.json`, shared by all their devices:
when the inbox was last visited and which of its matters are set aside.

They are conveniences, so a file that can't be read counts as none saved: the inbox still opens."""

from __future__ import annotations

import contextlib

from quasar_core.studio import store
from quasar_core.studio import times


def load() -> dict:
    try:
        saved = store.parse_json((store.studio_home() / "prefs.json").read_bytes())
    except (OSError, ValueError):
        saved = None
    if not isinstance(saved, dict):
        saved = {}
    visit, aside = saved.get("last_visit"), saved.get("set_aside")
    return {"last_visit": visit if times.is_utc(visit) else None,
            "set_aside": [key for key in aside if isinstance(key, str)] if isinstance(aside, list) else []}


@contextlib.contextmanager
def _changing():
    with store.locked("prefs"):
        prefs = load()
        yield prefs
        store.write_json("prefs.json", prefs)


def set_aside(key: str, aside: bool) -> None:
    with _changing() as prefs:
        prefs["set_aside"] = [k for k in prefs["set_aside"] if k != key] + [key] * aside


def forget(keys: set[str]) -> None:
    """Drop the keys of matters that no longer exist."""
    if keys:
        with _changing() as prefs:
            prefs["set_aside"] = [k for k in prefs["set_aside"] if k not in keys]


def visited(at: str) -> None:
    """Record a visit, unless a later one is known already."""
    with _changing() as prefs:
        prefs["last_visit"] = max(prefs["last_visit"] or at, at)
