"""Quasar Studio: a local web application for reading and steering nebulas across projects.

docs/studio.md says what Studio owns and which of quasar's functions it may call."""

from __future__ import annotations

from quasar_core import core


class StudioError(core.QuasarError):
    """A refusal or failure Studio reports, with a `code` that says which kind: not-found,
    invalid, conflict, refused or unavailable, and from the server also signed-out, bad-code,
    slow-down, too-large or internal. `server.STATUS` has the HTTP status of each."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
