"""Helpers the skill-eval commands share: input errors, atomic writes, stored paths, scrubbing and threads."""

from __future__ import annotations

import concurrent.futures
import hashlib
import os
import re
import tempfile
from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Write text to path through a temp file and a rename, so readers never see a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def sha256_file(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stored_path(path) -> str:
    """A path as files this tool writes store it: relative as given, absolute under home as ~/..."""
    text = str(path)
    if not os.path.isabs(text):
        return text
    home = str(Path.home()).rstrip(os.sep)
    if text == home:
        return "~"
    if text.startswith(home + os.sep):
        return "~" + text[len(home):]
    return text


def stored_to_path(text: str) -> Path:
    """The path a stored path names: ~ expanded to the home directory."""
    return Path(os.path.expanduser(text))


def scrub(text: str, repo=None) -> str:
    """text with the repository path (when given) as . and the home directory as ~, each as given
    and with symlinks resolved, and only where the path is not part of a longer name."""
    for root, short in ((repo, "."), (Path.home(), "~")):
        if root is None:
            continue
        forms = {str(root).rstrip(os.sep), os.path.realpath(root).rstrip(os.sep)}
        for form in sorted(filter(None, forms), key=len, reverse=True):
            text = re.sub(r"(?<![A-Za-z0-9_.-])" + re.escape(form) + r"(?![A-Za-z0-9_.-])", short, text)
    return text


def parallel(func, items: list, jobs: int) -> list:
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        return list(pool.map(func, items))


class InputError(Exception):
    """An input file is malformed, missing or stale; the command exits 2."""


def is_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def is_text(x) -> bool:
    return isinstance(x, str) and bool(x)


def indented(text: str, prefix: str) -> str:
    lines = text.strip().splitlines() or [""]
    return lines[0] + "".join(f"\n{prefix}{line}" for line in lines[1:])


def skill_name(skill: Path) -> str:
    """The skill's frontmatter name; without one, its folder's name for a SKILL.md, else its stem."""
    m = re.match(r"---\r?\n(.*?)\r?\n---", skill.read_text(), re.S)
    name = m and re.search(r"^name:\s*(.+?)\s*$", m.group(1), re.M)
    if name:
        return name.group(1).strip("'\"")
    return skill.parent.name if skill.name == "SKILL.md" else skill.stem


def inside(path: str, repo: Path) -> bool:
    resolved, root = Path(path).resolve(), repo.resolve()
    return resolved == root or root in resolved.parents


def mean(values: list) -> float | None:
    return round(sum(values) / len(values), 6) if values else None
