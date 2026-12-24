"""The files a run leaves in a nebula's folder, opened one folder at a time so that no symlink is
followed: the ledger, reviewers' reports, spec-defect reports and proofs."""

from __future__ import annotations

import errno
import os
import stat
import threading
from pathlib import Path

from quasar_core import core
from quasar_core.studio import StudioError

MAX_PART = 200_000   # bytes of a record given at once
REMEMBERED = 5000    # files whose parsed content is kept
# Where each kind of record is, in the nebula's folder: its folder and, below that, its file.
PLACES = {
    "review": lambda phase, number: ("reviews", phase, f"{number:03d}.md"),
    "defect": lambda phase, number: ("defects", phase, f"{number:03d}.md"),
    "proof": lambda phase, number: ("proofs", phase, core.CHECK_PROOFS, f"{number:03d}.md"),
    "archived-proof": lambda phase, number: ("proofs", phase, f"{number:03d}.md"),
    "latest-proof": lambda phase, number: ("proofs", f"{phase}.md"),
}
_remembered: dict[tuple, tuple] = {}
_guard = threading.Lock()


def place(kind: str, phase: str, number: int) -> tuple[str, ...]:
    if (kind not in PLACES or not core.NAME_RE.fullmatch(phase) or not 0 <= number <= 999
            or kind == "latest-proof" and number != 0):
        raise StudioError("not-found", "there is no such record")
    return PLACES[kind](phase, number)


def _open(folder: Path, parts: tuple[str, ...], last: int) -> int:
    """A descriptor of the file or folder at `parts` in `folder`; `last` is flags for it alone."""
    into = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    fd = os.open(folder, into)
    for n, part in enumerate(parts, 1):
        above = fd
        try:
            fd = os.open(part, into if n < len(parts) else os.O_RDONLY | os.O_NOFOLLOW | last, dir_fd=above)
        finally:
            os.close(above)
    return fd


def _open_file(folder: Path, parts: tuple[str, ...]) -> int:
    fd = _open(folder, parts, os.O_NONBLOCK)   # never waits on a pipe
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "not a regular file")
    return fd


def why(error: OSError) -> str:
    """Why a record can't be read, to follow its name."""
    if isinstance(error, FileNotFoundError):
        return "is missing"
    if error.errno in (errno.ELOOP, errno.ENOTDIR):
        return "isn't read, because it or a folder above it is a symlink"
    return f"can't be read: {error.strerror}"


def numbers(folder: Path, parts: tuple[str, ...]) -> list[int] | None:
    """The numbers of the rounds kept in a folder; None without that folder."""
    try:
        fd = _open(folder, parts, os.O_DIRECTORY)
    except FileNotFoundError:
        return None
    except OSError:
        return []
    try:
        return sorted(int(name[:3]) for name in os.listdir(fd) if core.ROUND_FILE.match(name))
    finally:
        os.close(fd)


def phases(folder: Path, kind: str) -> list[str]:
    """The phases that have a folder of this kind of record, a review or a defect."""
    try:
        fd = _open(folder, PLACES[kind]("", 0)[:1], os.O_DIRECTORY)
    except OSError:
        return []
    try:
        return sorted(name for name in os.listdir(fd) if core.NAME_RE.fullmatch(name))
    finally:
        os.close(fd)


def parsed(folder: Path, parts: tuple[str, ...], parse):
    """`parse(the file's bytes)`, kept until the file changes: don't change the value."""
    key = folder, parts, parse
    fd = _open_file(folder, parts)
    with open(fd, "rb") as f:
        st = os.fstat(fd)
        sign = st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
        with _guard:
            known = _remembered.get(key)
        if known and known[0] == sign:
            return known[1]
        value = parse(f.read())
    with _guard:
        if len(_remembered) >= REMEMBERED:
            _remembered.clear()
        _remembered[key] = sign, value
    return value


def part(folder: Path, kind: str, phase: str, number: int, offset: int) -> dict:
    """A record's text from byte `offset` on, as much as is given at once: `next` is where the
    following part starts, or None at the end."""
    parts = place(kind, phase, number)
    try:
        with open(_open_file(folder, parts), "rb") as f:
            size = os.fstat(f.fileno()).st_size
            f.seek(offset)
            data = f.read(MAX_PART)
    except FileNotFoundError:
        raise StudioError("not-found", "this record is missing") from None
    except OSError as e:
        raise StudioError("refused", f"this record {why(e)}") from None
    if offset + len(data) < size:
        data = _whole(data)
    end = offset + len(data)
    return {"text": data.decode(errors="replace"), "offset": offset, "next": end if end < size else None, "size": size}


def _whole(data: bytes) -> bytes:
    """`data` without a character cut off at its end."""
    for back in range(1, min(4, len(data)) + 1):
        lead = data[-back]
        if lead & 0xC0 != 0x80:   # where the last character starts
            length = 4 if lead >= 0xF0 else 3 if lead >= 0xE0 else 2 if lead >= 0xC0 else 1
            return data[:-back] if length > back else data
    return data
