"""The routes about Rex, its sessions and which nebulas are planned in them."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from quasar_core.studio import StudioError
from quasar_core.studio import linker
from quasar_core.studio import server
from quasar_core.studio import sessions
from quasar_core.studio.rex import SessionError


def _shown(services, binding_id: str) -> dict:
    """A binding as the page gets it."""
    state = services.sessions.state(binding_id)   # first: it may complete the binding
    bindings = services.sessions.all()
    binding = next((b for b in bindings if b["id"] == binding_id), None)
    if binding is None:
        raise SessionError("not-found", "Studio forgot this session meanwhile")
    return {**binding, "state": state, "offered": linker.offered(bindings, binding)}


def _host(services, host_id) -> dict | None:
    """The host with this ID as `Rex` takes one: None for this machine."""
    if not isinstance(host_id, str) or not host_id:
        raise SessionError("bad-id", "send the ID of one of Rex's hosts")
    if host_id == services.rex.status()["host_id"]:
        return None
    found = next((h for h in services.rex.hosts() if h["id"] == host_id), None)
    if found is None:
        raise SessionError("not-found", "Rex knows no such host, or can't reach it now")
    return None if found["this_machine"] else {"id": found["id"], "endpoint": found["endpoint"]}


def _rex(request: server.Request) -> dict:
    rex = request.services.rex
    status = rex.status()
    try:
        hosts = rex.hosts()
    except SessionError:   # `status` says why
        hosts = []
    return {"status": status, "hosts": hosts, "agents": rex.agents()}


def _rex_sessions(request: server.Request) -> dict:
    services = request.services
    host = _host(services, request.query.get("host"))
    bindings = services.sessions.all()

    def bound(row: dict) -> str | None:
        # A binding without a host ID was launched on this machine.
        return next((b["id"] for b in bindings if b["session_id"] == row["session_id"]
                     and (b["host_id"] == row["host_id"] or b["host_id"] is None and host is None)), None)
    return {"sessions": [{**row, "bound": bound(row)} for row in services.rex.sessions(host)]}


def _sessions(request: server.Request) -> dict:
    services = request.services

    def shown(binding: dict) -> dict | None:
        try:
            return _shown(services, binding["id"])
        except SessionError as e:
            if e.detail_code == "not-found":   # forgotten meanwhile
                return None
            raise
    with ThreadPoolExecutor(max_workers=8) as pool:
        return {"sessions": [s for s in pool.map(shown, services.sessions.all()) if s]}


def _session(request: server.Request) -> dict:
    return {"session": _shown(request.services, request.params["id"])}


def _nebula_session(request: server.Request) -> dict:
    services = request.services
    project = services.config.project(request.params["project"])
    folder = linker.nebula_folder(project, request.params["name"])
    binding = services.sessions.for_nebula(project, folder.name)
    if binding:
        return {"session": _shown(services, binding["id"]), "origin": None}
    return {"session": None, "origin": _origin(services, project, folder)}


def _origin(services, project: dict, folder) -> dict | None:
    """The session a nebula was planned in, when it is there to attach to this project."""
    block = linker.origin_block(folder)
    try:
        session_id = services.rex.session_of_block(block) if block else None
    except SessionError:   # Rex can't be asked now
        return None
    if session_id is None or any(b["session_id"] == session_id and sessions.same_project(b, project)
                                 for b in services.sessions.all()):
        return None
    seen = services.rex.inspect(None, session_id)
    return {"session_id": session_id, "label": seen["label"]} if seen["state"] == "live" else None


def _launch(request: server.Request) -> dict:
    body, services = request.body, request.services
    made = services.sessions.launch(body.get("request_id"), services.config.project(body.get("project")),
                                    body.get("agent"), body.get("label", ""))
    return {"session": _shown(services, made["id"])}


def _attach(request: server.Request) -> dict:
    body, services = request.body, request.services
    project = services.config.project(body.get("project"))
    made = services.sessions.attach(project, _host(services, body.get("host")), body.get("session_id"),
                                    body.get("confirm_outside") is True)
    return {"session": _shown(services, made["id"])}


def _relink(request: server.Request) -> dict:
    body, services = request.body, request.services
    services.sessions.relink(request.params["id"], _host(services, body.get("host")), body.get("session_id"),
                             body.get("confirm_outside") is True)
    return _session(request)


def _link(request: server.Request) -> dict:
    request.services.sessions.save_link(request.params["id"], request.body.get("url"))
    return _session(request)


def _nebula(request: server.Request) -> dict:
    services, name = request.services, request.body.get("nebula")
    binding = services.sessions.get(request.params["id"])
    project = services.config.project(binding["project"])
    if not sessions.same_project(binding, project):
        raise StudioError("conflict", "this session belongs to a project that was removed from Studio")
    services.sessions.link_nebula(binding["id"], linker.nebula_folder(project, name).name)
    return _session(request)


def _show(request: server.Request) -> dict:
    """Show a session in the Rex app of the machine Studio runs on, for a person who sits at it."""
    services = request.services
    if request.https:
        raise StudioError("refused", "Studio shows a session in Rex only to a browser on its own machine")
    binding = services.sessions.get(request.params["id"])
    if binding["session_id"] is None:
        raise StudioError("conflict", "Rex hasn't confirmed this session, so there is nothing to show")
    here = services.rex.status()["host_id"]
    if binding["endpoint"] is not None or here and binding["host_id"] not in (None, here):
        raise StudioError("refused", "this session is on another host than Studio")
    return services.rex.show(binding["session_id"])


def _forget(request: server.Request) -> dict:
    request.services.sessions.forget(request.params["id"])
    return {"forgotten": request.params["id"]}


server.route("GET", "/api/rex", _rex)
server.route("GET", "/api/rex/sessions", _rex_sessions)
server.route("GET", "/api/sessions", _sessions)
server.route("GET", "/api/sessions/<id>", _session)
server.route("GET", "/api/nebulas/<project>/<name>/session", _nebula_session)
server.route("POST", "/api/sessions/launch", _launch)
server.route("POST", "/api/sessions/attach", _attach)
server.route("POST", "/api/sessions/<id>/relink", _relink)
server.route("POST", "/api/sessions/<id>/link", _link)
server.route("POST", "/api/sessions/<id>/nebula", _nebula)
server.route("POST", "/api/sessions/<id>/show", _show)
server.route("POST", "/api/sessions/<id>/forget", _forget)
