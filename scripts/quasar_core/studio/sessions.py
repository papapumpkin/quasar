"""Which Rex session belongs to which planning conversation.

A binding ties a session, by its host ID and session ID, to a project and the nebulas planned
in it. Bindings are Studio's own records: changing or forgetting one never touches a session."""

from __future__ import annotations

import calendar
import contextlib
import os
import re
import time
import uuid
from pathlib import Path

from quasar_core import core
from quasar_core.studio import StudioError
from quasar_core.studio import store
from quasar_core.studio.rex import OutcomeUnknown, Rex, SessionError, no_session, valid_session

RETRY_SECONDS = 30   # Rex keeps idempotency keys for "a short time" it doesn't state
CWD_SECONDS = 3
MAX_LABEL = 128
MAX_LINK = 2048
STATUSES = ("creating", "bound", "failed", "unknown", "misplaced")
NEEDED = {"id", "request_id", "project", "project_path", "status", "host_id", "endpoint", "session_id",
          "nebulas", "created_at", "reason"}   # what a binding can't be read without
TIME = "%Y-%m-%dT%H:%M:%SZ"
UNKNOWN = ("Rex didn't confirm in time whether it created this session. "
           "If it is in Rex, attach it; Studio won't create it again")
NO_HOST = "Rex hasn't said which host this session is on"


def _not_found(binding_id) -> SessionError:
    return SessionError("not-found", f"no session {binding_id!r} in Studio")


def _project_of(binding: dict) -> tuple[str, str]:
    return binding["project"], binding["project_path"]


def same_project(binding: dict, project: dict) -> bool:
    return _project_of(binding) == (project["id"], project["path"])


def _host(binding: dict) -> dict:
    return {"id": binding["host_id"], "endpoint": binding["endpoint"]}


def _lacks_host(binding: dict) -> bool:
    return binding["session_id"] is not None and binding["host_id"] is None


def _is_folder(cwd: str, folder: str) -> bool:
    """Whether both paths lead to the same folder, whatever their spelling."""
    try:
        return os.path.samefile(cwd, folder)
    except (OSError, ValueError):
        return False


def _is_inside(cwd: str, folder: str) -> bool:
    here = Path(os.path.realpath(cwd))
    return any(_is_folder(str(p), folder) for p in (here, *here.parents))


class Sessions:
    def __init__(self, rex: Rex, path: Path, clock=time.time):
        self.rex, self.path, self.clock = rex, Path(path), clock

    # -- the store ------------------------------------------------------------
    def _now(self) -> str:
        return time.strftime(TIME, time.gmtime(self.clock()))

    def _load(self) -> list[dict]:
        """The bindings, newest last."""
        data = store.read_json(self.path.name, {"bindings": []}, self.path.parent)
        bindings = data.get("bindings") if isinstance(data, dict) else None
        if not isinstance(bindings, list) or not all(
                isinstance(b, dict) and NEEDED <= b.keys() and b["status"] in STATUSES for b in bindings):
            raise StudioError("unavailable", f"Studio's {self.path.name} doesn't hold its sessions; fix or remove it")
        return bindings

    def _expired(self, bindings: list[dict]) -> list[dict]:
        """The launches that went unanswered for too long to be tried again."""
        return [b for b in bindings if b["status"] == "creating" and not self._may_retry(b)]

    def _may_retry(self, binding: dict) -> bool:
        age = self.clock() - calendar.timegm(time.strptime(binding["created_at"], TIME))
        return 0 <= age <= RETRY_SECONDS

    @contextlib.contextmanager
    def _changing(self):
        """The bindings, to change and have saved, while nobody else changes them."""
        with store.locked("sessions", self.path.parent):
            bindings = self._load()
            for b in self._expired(bindings):
                b.update(status="unknown", reason=UNKNOWN)
            yield bindings
            store.write_json(self.path.name, {"bindings": bindings}, self.path.parent)

    @contextlib.contextmanager
    def _change(self, binding_id: str):
        """One binding, to change and have saved."""
        with self._changing() as bindings:
            yield self._pick(bindings, binding_id)

    @staticmethod
    def _pick(bindings: list[dict], binding_id: str) -> dict:
        found = next((b for b in bindings if b["id"] == binding_id), None)
        if found is None:
            raise _not_found(binding_id)
        return found

    def _bindings(self) -> list[dict]:
        bindings = self._load()
        if self._expired(bindings):
            with self._changing() as bindings:
                pass   # saves them as unknown
        return bindings

    def all(self) -> list[dict]:
        return self._bindings()[::-1]

    def get(self, id: str) -> dict:
        return self._pick(self._bindings(), id)

    def for_nebula(self, project: dict, nebula: str) -> dict | None:
        return next((b for b in self.all() if same_project(b, project) and nebula in b["nebulas"]), None)

    def _add(self, bindings: list[dict], project: dict, **fields) -> dict:
        binding = {"id": uuid.uuid4().hex, "request_id": None, "project": project["id"],
                   "project_path": project["path"], "status": "bound", "host_id": None, "endpoint": None,
                   "session_id": None, "label": "", "agent": None, "nebulas": [], "link": None,
                   "link_checked": False, "created_at": self._now(), "reason": None, **fields}
        bindings.append(binding)
        return binding

    # -- creating -------------------------------------------------------------
    def launch(self, request_id: str, project: dict, agent: str, label: str) -> dict:
        """Create a session for a planning conversation, once for each request ID."""
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", request_id):
            raise SessionError("bad-id", "a request ID is 1 to 64 letters, digits and '-'")
        # One launch at a time, so that a second one with the same ID finds the first one's result.
        with store.locked("launch", self.path.parent):
            known = next((b for b in self._bindings() if b["request_id"] == request_id), None)
            if known and known["status"] != "creating":
                return self._completed(known)
            if known:
                self._require_folder(known["project_path"])
                return self._create(known, first=False)
            label = self._label(project, label)
            self._require_folder(project["path"])
            if self.rex.installed(agent) is False:
                raise SessionError("agent-missing", f"the agent {agent!r} isn't installed on this machine")
            with self._changing() as bindings:
                binding = self._add(bindings, project, request_id=request_id, status="creating",
                                    label=label, agent=agent)
            return self._create(binding, first=True)

    @staticmethod
    def _label(project: dict, label: str) -> str:
        if not isinstance(label, str) or len(label) > MAX_LABEL or not label.isprintable():
            raise SessionError("bad-label", f"a session's name is one line of at most {MAX_LABEL} characters")
        return label.strip() or f"{project['label']} planning"

    @staticmethod
    def _require_folder(path: str) -> None:
        if not os.path.isdir(path):
            raise SessionError("no-project-folder", "the project's folder no longer exists")

    def _create(self, binding: dict, first: bool) -> dict:
        try:
            made = self.rex.create(f"quasar-studio-{binding['request_id']}", binding["label"],
                                   binding["project_path"], binding["agent"])
        except SessionError as e:
            # Only a first refusal shows that there is no session: an earlier try may have made one.
            refused = first and not isinstance(e, OutcomeUnknown)
            with self._change(binding["id"]) as binding:
                if binding["status"] == "creating":
                    binding.update(status="failed" if refused else "creating", reason=str(e))
            return binding
        session_id = made["session_id"]
        self._note(binding["id"], None, status="bound", host_id=made["host_id"], session_id=session_id,
                   reason="Studio hasn't checked which folder its terminal is in")
        cwd = self._settled_cwd(made["block_id"], binding["project_path"])
        found = {"reason": None}
        if cwd is None:
            found = {"reason": "Rex didn't say which folder its terminal is in"}
        elif not _is_folder(cwd, binding["project_path"]):
            found = {"status": "misplaced", "reason": f"the session {session_id} is open, but its terminal is in "
                                                      f"{cwd} instead of the project's folder"}
        return self._completed(self._note(binding["id"], session_id, **found))

    def _note(self, binding_id: str, expected: str | None, **fields) -> dict:
        """Save what a launch found out, unless the person has linked the binding to a session
        other than `expected` meanwhile."""
        with self._change(binding_id) as binding:
            if binding["session_id"] == expected:
                binding.update(fields)
                if _lacks_host(binding):
                    binding["reason"] = "; ".join(filter(None, (binding["reason"], NO_HOST)))
        return binding

    def _completed(self, binding: dict) -> dict:
        """The binding with its host ID, asked for again when Rex didn't give it at the launch.
        Only the host that has the session counts: Studio's files may be read on another one."""
        if not _lacks_host(binding):
            return binding
        host = {"id": self.rex.status()["host_id"], "endpoint": None}
        if not host["id"] or self.rex.inspect(host, binding["session_id"])["state"] != "live":
            return binding
        with self._change(binding["id"]) as current:
            if _lacks_host(current) and current["session_id"] == binding["session_id"]:
                reason = (current["reason"] or "").removesuffix(NO_HOST).removesuffix("; ")
                current.update(host_id=host["id"], reason=reason or None)
        return current

    def _settled_cwd(self, block_id: str, folder: str) -> str | None:
        """The folder of a new terminal: `folder` as soon as it is there, else the last one it was
        seen in, since the person's startup files may pass through others."""
        end, cwd = time.monotonic() + CWD_SECONDS, None
        while (left := end - time.monotonic()) > 0:
            cwd = self.rex.terminal_cwd(block_id, left) or cwd
            if cwd and _is_folder(cwd, folder):
                break
            time.sleep(min(0.1, max(0, end - time.monotonic())))
        return cwd

    # -- attaching ------------------------------------------------------------
    def attach(self, project: dict, host: dict | None, session_id: str, confirm_outside: bool = False) -> dict:
        valid_session(session_id)
        host = self._identified(host)

        def existing(bindings):
            # A binding without a host ID was launched on this machine.
            return next((b for b in bindings if same_project(b, project) and b["session_id"] == session_id
                         and (b["host_id"] or (not host["endpoint"] and host["id"])) == host["id"]), None)

        if found := existing(self._bindings()):
            return self._completed(found)
        label = self._require_fit(project["path"], host, session_id, confirm_outside)
        with self._changing() as bindings:
            binding = existing(bindings) or self._add(bindings, project, host_id=host["id"],
                                                      endpoint=host["endpoint"], session_id=session_id, label=label)
        return self._completed(binding)

    def relink(self, id: str, host: dict | None, session_id: str, confirm_outside: bool = False) -> dict:
        """Tie a binding to another session. The saved link led to the old one, so it goes, and
        which agent runs in the new one isn't known. Both stay when it is the same session."""
        valid_session(session_id)
        path = self._pick(self._bindings(), id)["project_path"]
        host = self._identified(host)
        label = self._require_fit(path, host, session_id, confirm_outside)
        with self._change(id) as binding:
            if binding["session_id"] != session_id:
                binding.update(agent=None, link=None, link_checked=False)
            binding.update(status="bound", reason=None, host_id=host["id"], endpoint=host["endpoint"],
                           session_id=session_id, label=label)
        return binding

    def _identified(self, host: dict | None) -> dict:
        """The host with its ID, and without an endpoint when it is this machine."""
        here = self.rex.status()
        if host is None or (here["host_id"] and host["id"] == here["host_id"]):
            if here["state"] != "ready":
                raise SessionError("rex", here["reason"])
            return {"id": here["host_id"], "endpoint": None}
        if not host["id"] or not host["endpoint"]:
            raise SessionError("rex", "that host can't be reached, so Studio can't tell which one it is")
        return {"id": host["id"], "endpoint": host["endpoint"]}

    def _require_fit(self, folder: str, host: dict, session_id: str, confirmed: bool) -> str:
        """Refuse a session that isn't there, or that isn't in the project unless the person
        confirmed it. Returns the session's label."""
        seen = self.rex.inspect(host, session_id)
        if seen["state"] == "gone":
            raise SessionError("not-found", "Rex has no such session")
        if seen["state"] != "live":
            raise SessionError("rex", seen["reason"])
        if not confirmed and host["endpoint"]:
            raise SessionError("outside-project", "that session is on another host, where Studio can't "
                                                  "see the files; confirm to use it all the same")
        if not confirmed and not any(_is_inside(cwd, folder) for cwd in seen["cwds"]):
            raise SessionError("outside-project", "no terminal of that session is in the project's folder; "
                                                  "confirm to use it all the same")
        return seen["label"]

    # -- a binding's details --------------------------------------------------
    def state(self, id: str) -> dict:
        binding = self._completed(self._pick(self._bindings(), id))
        if binding["session_id"]:
            seen = self.rex.inspect(_host(binding), binding["session_id"])
        else:
            seen = no_session("none", binding["reason"] or "Rex hasn't confirmed this session yet")
        return {**seen, "checked_at": self._now()}

    def link_nebula(self, id: str, nebula: str) -> dict:
        """Add a nebula to the ones planned in this session, taking it from any other binding."""
        if not isinstance(nebula, str) or not core.NAME_RE.fullmatch(nebula):
            raise SessionError("bad-id", "that is not a nebula's name")
        with self._changing() as bindings:
            binding = self._pick(bindings, id)
            for other in bindings:
                if other is not binding and nebula in other["nebulas"] and _project_of(other) == _project_of(binding):
                    other["nebulas"].remove(nebula)
            if nebula not in binding["nebulas"]:
                binding["nebulas"].append(nebula)
        return binding

    def adopt_nebula(self, id: str, nebula: str, session_id: str) -> None:
        """Add a nebula that was found to be planned in `session_id`, unless a binding holds it or
        this one has another session by now: only the person moves a nebula."""
        with self._changing() as bindings:
            binding = self._pick(bindings, id)
            held = any(nebula in b["nebulas"] for b in bindings if _project_of(b) == _project_of(binding))
            if binding["session_id"] == session_id and not held:
                binding["nebulas"].append(nebula)

    def save_link(self, id: str, url: str) -> dict:
        """Keep the link the person copied from Rex, checked as far as Rex can be asked."""
        if (not isinstance(url, str) or not url.startswith("rex://session") or len(url) > MAX_LINK
                or not re.fullmatch(r"[!-~]+", url)):
            raise SessionError("bad-link", "that is not a session link copied from Rex")
        before = self._completed(self._pick(self._bindings(), id))
        checked = self._leads_to(before, url.lower())
        with self._change(id) as binding:
            if (binding["endpoint"], binding["session_id"]) != (before["endpoint"], before["session_id"]):
                raise SessionError("other-session", "this was linked to another session meanwhile; "
                                                    "copy that session's link")
            binding.update(link=url, link_checked=checked)
        return binding

    def _leads_to(self, binding: dict, url: str) -> bool:
        """Whether a link is known to lead to the bound session."""
        def named(rex_id: str) -> bool:
            return rex_id.partition(":")[2] in url

        if binding["session_id"]:
            if named(binding["session_id"]):
                return True
            if any(map(named, self.rex.inspect(_host(binding), binding["session_id"])["window_ids"])):
                return True
        try:
            others = self.rex.sessions(_host(binding))
        except SessionError:
            return False
        if any(named(s["session_id"]) for s in others):
            raise SessionError("other-session", "that link leads to a different session")
        return False

    def forget(self, id: str) -> None:
        """Drop Studio's record. The session and its nebulas stay as they are."""
        with self._changing() as bindings:
            bindings.remove(self._pick(bindings, id))
