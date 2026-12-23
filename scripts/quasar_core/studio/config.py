"""Studio's own settings: the projects it shows, its port and its outside address.

They live in `$QUASAR_HOME/studio/config.json`. Reading creates nothing."""

from __future__ import annotations

import contextlib
import copy
import os
import re
from pathlib import Path

from quasar_core import core
from quasar_core import gitops
from quasar_core.studio import StudioError
from quasar_core.studio import store

DEFAULTS = {"projects": [], "port": 47800, "origin": None}
MAX_LABEL = 100
ORIGIN = re.compile(r"https://([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?|\[[0-9a-f:.]+\])(?::([0-9]{1,5}))?",
                    re.I | re.A)


def _is_project(entry) -> bool:
    return isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ("id", "label", "path"))


def _is_port(port) -> bool:
    return type(port) is int and 0 < port < 65536


def _is_origin(origin) -> bool:
    return origin is None or (isinstance(origin, str) and _origin_of(origin) == origin)


def _origin_of(url: str) -> str | None:
    """The origin as a browser writes it, or None when `url` is anything more or less than one."""
    parts = ORIGIN.fullmatch(url)
    if parts is None or not _is_port(int(parts[2] or 443)):
        return None
    port = int(parts[2] or 443)
    return f"https://{parts[1].lower()}" + ("" if port == 443 else f":{port}")


def load() -> dict:
    """The saved settings over the defaults. Damaged settings raise, so that nothing
    saves defaults over them."""
    try:
        saved = store.parse_json((store.studio_home() / "config.json").read_bytes())
    except FileNotFoundError:
        saved = {}
    except (OSError, ValueError) as e:
        raise StudioError("unavailable", f"Studio's config.json can't be read ({e}); fix or remove it")
    if (not isinstance(saved, dict) or not isinstance(saved.get("projects", []), list)
            or not all(_is_project(p) for p in saved.get("projects", []))
            or not _is_port(saved.get("port", DEFAULTS["port"]))
            or not _is_origin(saved.get("origin"))):
        raise StudioError("unavailable", "Studio's config.json doesn't hold its settings; fix or remove it")
    return {**copy.deepcopy(DEFAULTS), **saved}


def save(config: dict) -> None:
    store.write_json("config.json", config)


@contextlib.contextmanager
def _changing():
    """The settings, to change and have saved, while no other thread or process changes them."""
    with store.locked("config"):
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


def set_port(port: int) -> None:
    if not _is_port(port):
        raise StudioError("invalid", "a port is a number from 1 to 65535")
    with _changing() as config:
        config["port"] = port


def set_origin(url: str | None) -> str | None:
    """Save the address a proxy serves Studio at, or None for no such address."""
    origin = url if url is None else _origin_of(url)
    if url is not None and origin is None:
        raise StudioError("invalid", "an origin is https:// and a host, with a port if it isn't 443, and "
                                     "nothing after it, not even a slash: https://studio.example.net")
    with _changing() as config:
        config["origin"] = origin
    return origin
