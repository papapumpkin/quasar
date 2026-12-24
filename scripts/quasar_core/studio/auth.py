"""Signing in: one-time codes and browser sessions, kept only as hashes in `auth.json`.

Every check reads the file, so what a command changes holds in a running server at once."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time

from quasar_core.studio import StudioError
from quasar_core.studio import store

CODE_SECONDS = 10 * 60
IDLE_SECONDS = 30 * 24 * 3600
TOUCH_SECONDS = 3600       # a session's last use is written at most this often
WRONG_CODES, WRONG_SECONDS = 10, 60   # wrong codes answered as such in this many seconds


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def link(origin: str, code: str) -> str:
    """A sign-in address. Browsers keep the part after # to themselves."""
    return f"{origin}/#login={code}"


class Auth:
    """`codes` maps a code's hash to when it expires, `sessions` a session's to its last use."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._wrong: list[float] = []   # when the latest wrong codes came
        self._guard = threading.Lock()

    def new_code(self) -> str:
        code = secrets.token_urlsafe(24)
        with store.locked("auth"):
            data = self._load()
            data["codes"][_hash(code)] = self._clock() + CODE_SECONDS
            self._save(data)
        return code

    def sign_in(self, code: str) -> str:
        """Trade a code for a new session's token."""
        with store.locked("auth"):
            data = self._load()
            expires = data["codes"].pop(_hash(code), None)
            if expires is not None and self._clock() < expires:
                token = secrets.token_urlsafe(32)
                data["sessions"][_hash(token)] = self._clock()
                self._save(data)
                return token
        with self._guard:
            now = self._clock()
            self._wrong = [t for t in self._wrong if 0 <= now - t < WRONG_SECONDS]
            if len(self._wrong) >= WRONG_CODES:
                raise StudioError("slow-down", "too many wrong sign-in codes; wait a minute")
            self._wrong.append(now)
        raise StudioError("bad-code", "this sign-in link is wrong, used or expired; "
                                      "`quasar.py studio link` makes a new one")

    def signed_in(self, token: str) -> bool:
        key, now = _hash(token), self._clock()
        used = self._load()["sessions"].get(key)
        if used is None or now - used >= IDLE_SECONDS:
            return False
        if now - used >= TOUCH_SECONDS:
            with store.locked("auth"):
                data = self._load()
                if key not in data["sessions"]:   # signed out meanwhile
                    return False
                data["sessions"][key] = now
                self._save(data)
        return True

    def sign_out(self, token: str) -> None:
        with store.locked("auth"):
            data = self._load()
            if data["sessions"].pop(_hash(token), None) is not None:
                self._save(data)

    def sign_out_all(self) -> None:
        """End every session, and make the links not used yet useless."""
        with store.locked("auth"):
            store.write_json("auth.json", {"codes": {}, "sessions": {}})

    def _load(self) -> dict:
        try:
            data = store.parse_json((store.studio_home() / "auth.json").read_bytes())
        except FileNotFoundError:
            return {"codes": {}, "sessions": {}}
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or not all(
                isinstance(data.get(part), dict) and all(type(t) in (int, float) for t in data[part].values())
                for part in ("codes", "sessions")):
            raise StudioError("unavailable", "Studio's auth.json can't be read; "
                                             "`quasar.py studio sign-out` starts a new one")
        return data

    def _save(self, data: dict) -> None:
        now = self._clock()
        store.write_json("auth.json", {
            "codes": {key: expires for key, expires in data["codes"].items() if now < expires},
            "sessions": {key: used for key, used in data["sessions"].items() if now - used < IDLE_SECONDS}})
