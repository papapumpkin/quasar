"""What `quasar.py studio ACTION` does and prints."""

from __future__ import annotations

import os
import subprocess
import webbrowser

from quasar_core import core
from quasar_core import gitops
from quasar_core import studio
from quasar_core.studio import StudioError
from quasar_core.studio import auth
from quasar_core.studio import config
from quasar_core.studio import service
from quasar_core.studio import store


def run(args) -> int:
    return ACTIONS[args.action](args)


def _sign_in_link(origin: str) -> str:
    return auth.link(origin, auth.Auth().new_code())


def _start(args) -> int:
    if args.foreground and service.running() is None:
        return _serve_here(args)
    live = service.start(args.port)
    address = service.loopback(live["port"])
    print(f"Studio is running at {address}/")
    link = _sign_in_link(address)
    if args.no_open or args.foreground or not webbrowser.open(link):
        print(f"Sign in once, within 10 minutes: {link}")
    return 0


def _serve_here(args) -> int:
    def started(info: dict) -> None:
        if args.port:
            config.set_port(args.port)
        address = service.loopback(info["port"])
        print(f"Studio is running at {address}/ until you press Ctrl-C\n"
              f"Sign in once, within 10 minutes: {_sign_in_link(address)}", flush=True)

    try:
        service.serve(config.load()["port"] if args.port is None else args.port, started)
    except KeyboardInterrupt:
        print("ok: Studio stopped")
    return 0


def _stop(args) -> int:
    print("ok: Studio stopped" if service.stop() else "ok: Studio was not running")
    return 0


def _status(args) -> int:
    live = service.running()
    if live:
        print(f"Studio is running at {service.loopback(live['port'])}/ (quasar {live['version']}, "
              f"process {live['pid']}, since {live['started']})")
        return 0
    pid = service.unproven()
    print(f"Studio isn't answering: process {pid} is recorded as its server but doesn't prove that it is"
          if pid else "Studio isn't running")
    return core.EXIT_FAIL


def _projects(args) -> int:
    if not config.projects():
        print("Studio shows no projects yet; `quasar.py studio add` in a repository adds it")
    for project in config.projects():
        print(f"{project['id']}\t{project['label']}\t{project['path']}")
    return 0


def _add(args) -> int:
    try:
        with studio.git_limit():
            added = config.add_project(args.path or gitops.repo_root(os.getcwd()), args.label)
    except subprocess.TimeoutExpired:
        raise StudioError("unavailable", f"Git didn't answer within {studio.GIT_SECONDS} seconds, so no "
                                         "project was added") from None
    print(f"ok: Studio shows {added['label']} as {added['id']}")
    return 0


def _remove(args) -> int:
    config.remove_project(args.project)
    print(f"ok: Studio no longer shows {args.project}; its nebulas are as they were")
    return 0


def _link(args) -> int:
    live = service.running()
    if live is None:
        raise StudioError("unavailable", "Studio isn't running; run `quasar.py studio start` first")
    for origin in filter(None, (service.loopback(live["port"]), config.load()["origin"])):
        print(_sign_in_link(origin))
    return 0


def _origin(args) -> int:
    if args.clear:
        config.set_origin(None)
        print("ok: Studio answers on this machine's own address only")
    elif args.url is not None:
        print(f"ok: Studio also answers at {config.set_origin(args.url)}")
    else:
        print(config.load()["origin"] or "no origin is configured")
    return 0


def _sign_out(args) -> int:
    auth.Auth().sign_out_all()
    print("ok: every browser is signed out, and links not used yet no longer work")
    return 0


def _uninstall(args) -> int:
    held = service.held_files()
    if args.yes:
        service.uninstall()
        print("ok: Studio's folder is removed; your nebulas are as they were")
        return 0
    if not store.studio_home().exists():
        print("ok: Studio has no folder, so there is nothing to remove")
        return 0
    print(f"{store.studio_home()} holds:")
    for path in held:
        print(f"  {path.name}")
    print("Nothing was removed. To stop Studio and delete this folder, add --yes. Nebulas stay.")
    return core.EXIT_FAIL


ACTIONS = {"start": _start, "stop": _stop, "status": _status, "projects": _projects, "add": _add,
           "remove": _remove, "link": _link, "origin": _origin, "sign-out": _sign_out, "uninstall": _uninstall}
