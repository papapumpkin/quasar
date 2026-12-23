"""Studio's own folder, `$QUASAR_HOME/studio/`: private JSON files, replaced whole and changed
under a lock. Reading creates nothing."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
from pathlib import Path

from quasar_core import nebula_store

MAX_DEPTH = 100   # lists and objects inside one another; json, deepcopy and dumps fail far above it


def studio_home() -> Path:
    return nebula_store.quasar_home() / "studio"


def made_home() -> Path:
    """The studio folder, made if needed and private to this user."""
    home = studio_home()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    return home


def parse_json(data: str | bytes):
    """json.loads, with a ValueError also for nesting too deep to work with."""
    try:
        value = json.loads(data)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    level = [value]
    for _ in range(MAX_DEPTH):
        level = [child for item in level if isinstance(item, (dict, list))
                 for child in (item.values() if isinstance(item, dict) else item)]
        if not level:
            return value
    raise ValueError("nested too deeply")


def write_json(name: str, data) -> None:
    home = made_home()
    fd, tmp = tempfile.mkstemp(dir=home, prefix=f".{name}-")   # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, home / name)
    except BaseException:
        os.unlink(tmp)
        raise


def open_lock(name: str) -> int:
    return os.open(made_home() / f"{name}.lock", os.O_WRONLY | os.O_CREAT, 0o600)


@contextlib.contextmanager
def locked(name: str):
    """Keep every other thread and process that locks `name` out meanwhile."""
    with os.fdopen(open_lock(name), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield
