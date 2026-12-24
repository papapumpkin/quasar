"""A nebula folder's files, read into memory once and never followed out of the project.

A snapshot is built from the bytes held here, so an edit made meanwhile can't mix with
them, and `current` tells later whether any of the files has changed since."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

from quasar_core.studio import StudioError

REREADS = 5   # tries at reading a file that changes during the read


class NebulaFiles:
    def __init__(self, root: Path, folder: Path):
        self.root = os.path.realpath(root)   # the project's state folder: nothing outside it is read
        self.folder = folder
        self.held: dict[Path, bytes] = {}
        self.signs: dict[Path, tuple] = {}   # what each file looked like when it was read
        self.phase_paths: list[Path] = []

    def sign(self, path: Path) -> tuple:
        """(where the path leads, its identity): the identity is None outside the project's
        folder, an errno when there is no telling, else the numbers any change alters."""
        real = os.path.realpath(path)
        if not Path(real).is_relative_to(self.root):
            return real, None
        try:
            st = os.stat(real)
        except OSError as e:
            return real, e.errno
        return real, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def list_phases(self) -> list[Path]:
        phases = self.folder / "phases"
        self._require_inside(phases, self.sign(phases))
        try:
            names = os.listdir(phases)
        except (FileNotFoundError, NotADirectoryError):
            return []
        return sorted(phases / name for name in names if name.endswith(".md"))

    def _require_inside(self, path: Path, sign: tuple) -> None:
        if sign[1] is None:
            raise StudioError("refused", f"{path.name} leads outside the project's quasar folder, "
                                         "so it isn't read")

    def read(self, path: Path) -> bytes | None:
        """Read and hold a file; None when there is none. Raises StudioError `refused` for one
        outside the project's folder and OSError for one that can't be read."""
        self.held.pop(path, None)
        for _ in range(REREADS):
            sign = self.signs[path] = self.sign(path)
            self._require_inside(path, sign)
            if sign[1] == errno.ENOENT:
                return None
            data = _read_regular(sign[0])
            if self.sign(path) == sign:
                break
        self.held[path] = data
        return data

    def current(self) -> bool:
        """Whether every file is still as it was read."""
        try:
            listed = self.list_phases()
        except OSError:
            return False
        return listed == self.phase_paths and all(self.sign(p) == sign for p, sign in self.signs.items())

    def modified_ns(self, path: Path) -> int | None:
        identity = self.signs[path][1]
        return identity[3] if isinstance(identity, tuple) else None

    def newest_ns(self) -> int:
        """The newest change of any file read, or of the folder when there is none."""
        times = [t for t in map(self.modified_ns, self.signs) if t is not None]
        return max(times) if times else self.folder.stat().st_mtime_ns


def _read_regular(real: str) -> bytes:
    fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)   # never waits on a pipe
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        with open(fd, "rb", closefd=False) as f:
            return f.read()
    finally:
        os.close(fd)


class HeldPath:
    """The part of Path that quasar's readers use, answered from the held files only."""

    def __init__(self, path: Path, held: dict[Path, bytes]):
        self.path, self.held = path, held
        self.name = path.name

    def __truediv__(self, name: str) -> HeldPath:
        return HeldPath(self.path / name, self.held)

    def __str__(self) -> str:
        return str(self.path)

    def exists(self) -> bool:
        return self.path in self.held

    def read_bytes(self) -> bytes:
        if self.path not in self.held:
            raise FileNotFoundError(errno.ENOENT, "not held", str(self.path))
        return self.held[self.path]

    def read_text(self, errors: str = "strict") -> str:
        return self.read_bytes().decode("utf-8", errors).replace("\r\n", "\n").replace("\r", "\n")
