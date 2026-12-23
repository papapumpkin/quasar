"""Studio's own settings: the projects it shows, its port and its outside address.

They live in `$QUASAR_HOME/studio/config.json`. Reading creates nothing."""

from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import re
import tempfile
from pathlib import Path

from quasar_core import core
from quasar_core import gitops
from quasar_core import nebula_store
from quasar_core.studio import StudioError

DEFAULTS = {"projects": [], "port": 47800, "origin": None}
MAX_LABEL = 100


def studio_home() -> Path:
    return nebula_store.quasar_home() / "studio"


def _made_home() -> Path:
    """The studio folder, made if needed and private to this user."""
    home = studio_home()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    return home


def _is_project(entry) -> bool:
    return isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ("id", "label", "path"))


def load() -> dict:
    """The saved settings over the defaults. Damaged settings raise, so that nothing
    saves defaults over them."""
    try:
        saved = json.loads((studio_home() / "config.json").read_bytes())
    except FileNotFoundError:
        saved = {}
    except (OSError, ValueError) as e:
        raise StudioError("unavailable", f"Studio's config.json can't be read ({e}); fix or remove it")
    if (not isinstance(saved, dict) or not isinstance(saved.get("projects", []), list)
            or not all(_is_project(p) for p in saved.get("projects", []))):
        raise StudioError("unavailable", "Studio's config.json doesn't hold its settings; fix or remove it")
    return {**copy.deepcopy(DEFAULTS), **saved}


def save(config: dict) -> None:
    home = _made_home()
    fd, tmp = tempfile.mkstemp(dir=home, prefix=".config-", suffix=".json")   # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(config, f, indent=2)
            f.write("\n")
        os.replace(tmp, home / "config.json")
    except BaseException:
        os.unlink(tmp)
        raise


@contextlib.contextmanager
def _changing():
    """The settings, to change and have saved, while no other thread or process changes them."""
    fd = os.open(_made_home() / "config.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        config = load()
        yield config
        save(config)


def projects() -> list[dict]:
    return [{k: p[k] for k in ("id", "label", "path")} for p in load()["projects"]]


def project(project_id: str) -> dict:
    found = next((p for p in projects() if p["id"] == project_id), None)
    if found is None:
        raise StudioError("not-found", f"no project {project_id!r} in Studio")
    return found


def _main_tree(path: str | Path) -> str:
    """The main working tree of the repository whose root, or a linked worktree's, is `path`."""
    refusal = StudioError("invalid", f"{path} is not the root of a Git repository")
    try:
        if not os.path.isdir(path):
            raise refusal
        top = gitops.git("rev-parse", "--show-toplevel", cwd=path)
        if not os.path.samefile(top, path):
            raise refusal
        return str(gitops.repo_root(path).resolve())
    except StudioError:
        raise
    except (core.QuasarError, ValueError):   # ValueError: a null character in the path
        raise refusal
    except OSError as e:
        raise StudioError("unavailable", f"{path} can't be checked: {e.strerror}")


def add_project(path: str | Path, label: str | None = None) -> dict:
    root = _main_tree(path)
    label = Path(root).name if label is None else label
    if not isinstance(label, str) or not label.strip() or len(label) > MAX_LABEL or not label.isprintable():
        raise StudioError("invalid", f"a project's label must be one line of 1 to {MAX_LABEL} characters")
    label = label.strip()
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "project"
    with _changing() as config:
        known = next((p for p in config["projects"] if p["path"] == root), None)
        if known is None:
            taken = {p["id"] for p in config["projects"]}
            unique, n = slug, 2
            while unique in taken:
                unique, n = f"{slug}-{n}", n + 1
            known = {"id": unique, "label": label, "path": root}
            config["projects"].append(known)
        return dict(known)


def remove_project(project_id: str) -> None:
    """Take a project out of Studio. Its nebulas and repository stay as they are."""
    project(project_id)
    with _changing() as config:
        config["projects"] = [p for p in config["projects"] if p["id"] != project_id]
