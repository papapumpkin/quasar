"""A `git` for tests that hangs in one repository, answers as the real one in every other, and
notes the folder of each call.

    fake = fake_git.install(folder, hangs=repo)
    with fake.first_on_path(): ...     # calls that hang then end with the block
    fake.calls(repo)                   # how often git was started there"""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
from pathlib import Path
from unittest import mock

# `gitops.run_git` gives the folder with -C. Taking `hold` away ends a call that hangs.
SCRIPT = """#!/bin/sh
printf '%s\\n' "$2" >> {log}
case "$2" in
  {hangs}|{hangs}/*) while [ -e {hold} ]; do sleep 0.1; done; exit 1 ;;
esac
exec {real} "$@"
"""


class FakeGit:
    def __init__(self, folder: Path):
        self.folder, self.log, self.hold = folder, folder / "log", folder / "hold"

    @contextlib.contextmanager
    def first_on_path(self):
        self.hold.touch()
        try:
            with mock.patch.dict(os.environ, {"PATH": f"{self.folder}{os.pathsep}{os.environ['PATH']}"}):
                yield
        finally:
            self.hold.unlink()

    def calls(self, repo: Path | None = None) -> int:
        """How often git was started in `repo`, or anywhere."""
        seen = [Path(line) for line in self.log.read_text().splitlines()]
        return sum(repo is None or folder.is_relative_to(repo) for folder in seen)


def install(folder: Path, hangs: Path) -> FakeGit:
    fake = FakeGit(folder)
    folder.mkdir(parents=True)
    fake.log.touch()
    places = {"log": fake.log, "hold": fake.hold, "hangs": hangs, "real": shutil.which("git")}
    (folder / "git").write_text(SCRIPT.format(**{name: shlex.quote(str(path)) for name, path in places.items()}))
    (folder / "git").chmod(0o755)
    return fake
