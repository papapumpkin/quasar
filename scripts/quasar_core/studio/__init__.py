"""Quasar Studio: a local web application for reading and steering nebulas across projects.

docs/studio.md says what Studio owns and which of quasar's functions it may call."""

from __future__ import annotations

import time

from quasar_core import core
from quasar_core import gitops

GIT_SECONDS = 20   # the longest a request, a round of a background loop or `studio add` waits for git


def git_limit():
    """The deadline, as a context manager, of all git run for one request, round or command. It is a
    backstop: Studio gives the repository it stored rather than ask git for it."""
    return gitops.deadline(time.monotonic() + GIT_SECONDS)


class StudioError(core.QuasarError):
    """A refusal or failure Studio reports, with a `code` that says which kind: not-found,
    invalid, conflict, refused or unavailable, and from the server also signed-out, bad-code,
    slow-down, too-large or internal. `server.STATUS` has the HTTP status of each."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
