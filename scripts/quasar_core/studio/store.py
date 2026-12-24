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
from quasar_core.studio import StudioError

MAX_DEPTH = 100   # lists and objects inside one another; json, deepcopy and dumps fail far above it


def studio_home() -> Path:
    return nebula_store.quasar_home() / "studio"


def made_home(home: Path | None = None) -> Path:
    """The studio folder, or `home` in its place, made if needed and private to this user."""
    home = home or studio_home()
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


def read_json(name: str, missing, home: Path | None = None):
    """What the file holds, or `missing` without one. A damaged file raises, so that nothing
    saves over it."""
    try:
        return parse_json(((home or studio_home()) / name).read_bytes())
    except FileNotFoundError:
        return missing
    except (OSError, ValueError) as e:
        raise StudioError("unavailable", f"Studio's {name} can't be read ({e}); fix or remove it")


def write_json(name: str, data, home: Path | None = None) -> None:
    home = made_home(home)
    fd, tmp = tempfile.mkstemp(dir=home, prefix=f".{name}-")   # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, home / name)
    except BaseException:
        os.unlink(tmp)
        raise


def open_lock(name: str, home: Path | None = None) -> int:
    return os.open(made_home(home) / f"{name}.lock", os.O_WRONLY | os.O_CREAT, 0o600)


@contextlib.contextmanager
def locked(name: str, home: Path | None = None):
    """Keep every other thread and process that locks `name` out meanwhile."""
    with os.fdopen(open_lock(name, home), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield
