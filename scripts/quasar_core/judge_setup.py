"""Set up and release the fast judge's local server: Ollama serving Nimble.

`quasar.py judge-setup` takes the machine from whatever state it is in to a
working judge, one step at a time (config, binary, version, server, model,
probe). `quasar.py judge-stop` unloads the model and stops the server if
judge-setup started it. Only a managed config (a local URL and the default
model) gets the Ollama steps. Only the Python standard library is used.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from quasar_core import judge

SERVER_WAIT_SECONDS = 30
STOP_GRACE_SECONDS = 10
MIN_VERSION = (0, 35, 0)
STATE_FILE = "judge-server.json"
STOP_MARKER = "judge-stop.marker"
LOG_FILE = "ollama.log"
INSTALL_COMMAND = "curl -fsSL https://ollama.com/install.sh | sh"
DOWNLOAD_PAGE = "https://ollama.com/download"
LOCAL_HOSTS = ("127.0.0.1", "localhost")
PLATFORMS = ("darwin", "linux")
HTTP_TIMEOUT = 2.0
COMMAND_TIMEOUT = 60

VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
PERCENT_RE = re.compile(r"(\d{1,3})%")

Version = tuple[int, int, int]


class StopRequested(Exception):
    """judge-stop ran while setup was working."""


# --------------------------------------------------------------------------
# Facts about the machine
# --------------------------------------------------------------------------

def is_managed(config: judge.JudgeConfig | None) -> bool:
    """A local URL and the default model, with or without a tag: an Ollama
    server quasar may install, start and stop."""
    if config is None:
        return False
    host = urllib.parse.urlsplit(config.url).hostname
    name = config.model.partition(":")[0]
    return host in LOCAL_HOSTS and name == judge.DEFAULT_MODEL


def platform(env: Mapping[str, str]) -> str:
    override = env.get("QUASAR_JUDGE_PLATFORM")
    if override:
        return override
    return "linux" if sys.platform.startswith("linux") else sys.platform


def server_wait(env: Mapping[str, str]) -> float:
    raw = env.get("QUASAR_JUDGE_SETUP_WAIT")
    if not raw:
        return SERVER_WAIT_SECONDS
    try:
        return max(0.0, float(raw))
    except ValueError:
        return SERVER_WAIT_SECONDS


def parse_version(text: str) -> Version | None:
    match = VERSION_RE.search(text)
    return tuple(int(n) for n in match.groups()) if match else None


def binary_version(text: str) -> Version | None:
    """The installed binary's version from `ollama --version`, which may also
    print the running server's version and warnings, in any order."""
    for pattern in (r"client version is\s+(\S+)", r"version is\s+(\S+)"):
        match = re.search(pattern, text)
        if match and parse_version(match.group(1)):
            return parse_version(match.group(1))
    return parse_version(text)


def shown(version: Version | None) -> str:
    return ".".join(map(str, version)) if version else "unknown"


def model_present(wanted: str, names: list[str]) -> bool:
    """Whether Ollama's model list has `wanted`: an untagged name matches any
    tag of it, a tagged one only itself (`nimble` is `nimble:latest`)."""
    def full(name: str) -> str:
        return name if ":" in name else name + ":latest"
    if ":" not in wanted:
        return any(n == wanted or n.startswith(wanted + ":") for n in names)
    return full(wanted) in {full(n) for n in names}


def read_state(home: Path) -> dict | None:
    """judge-server.json when it says quasar started the server."""
    try:
        state = json.loads((home / STATE_FILE).read_text())
    except (OSError, ValueError):
        return None
    if isinstance(state, dict) and state.get("started_by") == "quasar":
        return state
    return None


def write_state(home: Path, method: str, pid: int | None) -> None:
    home.mkdir(parents=True, exist_ok=True)
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (home / STATE_FILE).write_text(json.dumps(
        {"started_by": "quasar", "method": method, "pid": pid, "at": at}) + "\n")


def is_ollama_process(pid: int, env: Mapping[str, str]) -> bool:
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], env=dict(env),
                             stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             timeout=COMMAND_TIMEOUT).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return os.path.basename(out) == "ollama"


def is_alive(pid: int, env: Mapping[str, str]) -> bool:
    try:
        os.waitpid(pid, os.WNOHANG)   # reaps it if it is our child
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        stat = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], env=dict(env),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=COMMAND_TIMEOUT).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(stat) and not stat.startswith("Z")


def terminate(pid: int, env: Mapping[str, str]) -> None:
    """SIGTERM, then SIGKILL if it is still alive after STOP_GRACE_SECONDS."""
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + STOP_GRACE_SECONDS
    while time.monotonic() < deadline:
        if not is_alive(pid, env):
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    while is_alive(pid, env):
        time.sleep(0.05)


def last_line(text: str) -> str:
    lines = [ANSI_RE.sub("", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    return lines[-1] if lines else "no output"


# --------------------------------------------------------------------------
# judge-setup
# --------------------------------------------------------------------------

class Setup:
    def __init__(self, home: Path, env: Mapping[str, str], dry_run: bool,
                 out: Callable[[str], None], enable: bool = False):
        self.home = Path(home)
        self.dry = dry_run
        self.enable = enable
        self.out = out
        self.platform = platform(env)
        self.wait = server_wait(env)
        self.started_at = time.time()
        self.env = dict(env)
        self.config: judge.JudgeConfig | None = None
        self.managed = False
        self.binary: Version | None = None
        self.acting = False          # a dry run found something it would do
        self.server_up = False
        self.started: str | None = None          # "brew" or "serve", this run
        self.serve_proc: subprocess.Popen | None = None
        self.probe_passed = False

    # ---- helpers --------------------------------------------------------

    def which(self, name: str) -> str | None:
        return shutil.which(name, path=self.env.get("PATH", ""))

    def command_env(self) -> dict[str, str]:
        env = dict(self.env)
        if self.config is not None:
            netloc = urllib.parse.urlsplit(self.config.url).netloc.rpartition("@")[2]
            env["OLLAMA_HOST"] = netloc
        return env

    def run(self, *args: str, timeout: float | None = COMMAND_TIMEOUT) -> tuple[int, str]:
        """Run a command; (exit code, output). A missing program or a timeout
        is exit code 127 or 124."""
        try:
            proc = subprocess.run(list(args), env=self.command_env(), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                  timeout=timeout)
        except FileNotFoundError:
            return 127, f"{args[0]}: not found"
        except subprocess.TimeoutExpired:
            return 124, f"timed out after {timeout:g} s"
        return proc.returncode, proc.stdout

    def get(self, path: str) -> dict | None:
        url = self.config.url.rstrip("/") + path
        try:
            with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT) as response:
                data = json.loads(response.read())
        except (OSError, ValueError, urllib.error.URLError):
            return None
        return data if isinstance(data, dict) else None

    def server_version(self) -> Version | None:
        """The running server's version, None when it doesn't answer."""
        data = self.get("/api/version")
        if data is None:
            return None
        return parse_version(str(data.get("version", ""))) or (0, 0, 0)

    def stop_requested(self) -> bool:
        try:
            return (self.home / STOP_MARKER).stat().st_mtime > self.started_at
        except OSError:
            return False

    def check_stop(self) -> None:
        if not self.dry and self.stop_requested():
            raise StopRequested

    def brew_service(self) -> str | None:
        """The ollama line's status in `brew services list` ('' if it has none),
        or None when Homebrew has no ollama service."""
        if not self.which("brew"):
            return None
        code, out = self.run("brew", "services", "list")
        if code != 0:
            return None
        for line in out.splitlines():
            fields = line.split()
            if fields and fields[0] == "ollama":
                return fields[1] if len(fields) > 1 else ""
        return None

    def can_run_installer(self) -> bool:
        if os.geteuid() == 0:
            return True
        return self.which("sudo") is not None and self.run("sudo", "-n", "true")[0] == 0

    def install(self, verb: str) -> tuple[str, str]:
        """Install or upgrade Ollama: Homebrew where there is one, else the
        official installer on Linux."""
        if self.which("brew"):
            command = ("brew", verb, "ollama")
            if self.dry:
                self.acting = True
                return "skipped", f"dry run: would run {' '.join(command)}"
            code, out = self.run(*command, timeout=None)
            if code != 0:
                return "failed", f"{' '.join(command)} exited {code}: {last_line(out)}"
            return "done", f"ran {' '.join(command)}"
        if self.platform == "darwin":
            return "failed", f"Homebrew isn't installed; install Ollama from {DOWNLOAD_PAGE}"
        if self.platform != "linux":
            return "failed", f"quasar can't install Ollama on {self.platform}; see {DOWNLOAD_PAGE}"
        if not self.can_run_installer():
            return "failed", f"the installer needs root without a password; run: {INSTALL_COMMAND}"
        if self.dry:
            self.acting = True
            return "skipped", f"dry run: would run {INSTALL_COMMAND}"
        code, out = self.run("sh", "-c", INSTALL_COMMAND, timeout=None)
        if code != 0:
            return "failed", f"{INSTALL_COMMAND} exited {code}: {last_line(out)}"
        return "done", f"ran {INSTALL_COMMAND}"

    def read_binary_version(self) -> Version | None:
        code, out = self.run("ollama", "--version")
        return binary_version(out) if code == 0 else None

    def needed(self) -> Version:
        return max(MIN_VERSION, self.binary or MIN_VERSION)

    def wait_for_server(self) -> Version | None:
        """Wait until the server answers with a version that isn't stale."""
        deadline = time.monotonic() + self.wait
        while True:
            version = self.server_version()
            if version is not None and version >= self.needed():
                return version
            if self.serve_proc is not None and self.serve_proc.poll() is not None:
                return None
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.1)

    def start_serve(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        with open(self.home / LOG_FILE, "ab") as log:
            self.serve_proc = subprocess.Popen(
                [self.which("ollama") or "ollama", "serve"], env=self.command_env(),
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True)
        self.started = "serve"
        write_state(self.home, "serve", self.serve_proc.pid)

    def brew_services(self, verb: str) -> tuple[int, str]:
        code, out = self.run("brew", "services", verb, "ollama")
        if code == 0:
            self.started = "brew"
            write_state(self.home, "brew", None)
        return code, out

    def release(self) -> None:
        """Stop whatever this run started (judge-stop may have already)."""
        if self.started == "serve" and self.serve_proc is not None:
            if self.serve_proc.poll() is None:
                terminate(self.serve_proc.pid, self.env)
            self.serve_proc.wait()
        elif self.started == "brew" and read_state(self.home) is not None:
            self.run("brew", "services", "stop", "ollama")
        if self.started:
            (self.home / STATE_FILE).unlink(missing_ok=True)

    # ---- steps ----------------------------------------------------------

    def step_config(self) -> tuple[str, str]:
        path = self.home / judge.CONFIG_FILE
        env = self.env
        written = None
        if not path.exists():
            written = {"url": env.get("QUASAR_JUDGE_URL") or judge.DEFAULT_URL,
                       "model": judge.DEFAULT_MODEL}
            env = {**env, "QUASAR_JUDGE_URL": written["url"]}
        try:
            config = judge.load_config(self.home, env)
        except ValueError as e:
            return "failed", str(e)
        self.config = config
        self.managed = is_managed(config)
        if written is None:
            return "ok", f"{path} (url {judge.shown_url(config.url)}, model {config.model})"
        what = f"{path} (url {judge.shown_url(written['url'])}, model {written['model']})"
        if self.dry:
            self.acting = True
            return "skipped", f"dry run: would write {what}"
        self.home.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(written, indent=2) + "\n")
        return "done", f"wrote {what}"

    def unmanaged(self) -> tuple[str, str]:
        return "skipped", (f"{judge.shown_url(self.config.url)} with model {self.config.model} "
                           "isn't a local Ollama Nimble; quasar doesn't manage this server")

    def step_binary(self) -> tuple[str, str]:
        if not self.managed:
            return self.unmanaged()
        found = self.which("ollama")
        if found:
            return "ok", found
        status, detail = self.install("install")
        if status != "done":
            return status, detail
        if not self.which("ollama"):
            return "failed", f"{detail}, but ollama still isn't on PATH"
        return status, detail

    def step_version(self) -> tuple[str, str]:
        if not self.managed:
            return self.unmanaged()
        if not self.which("ollama"):
            return "skipped", "dry run: ollama isn't installed yet"
        self.binary = self.read_binary_version()
        if self.binary is None:
            return "failed", "can't read a version from ollama --version"
        if self.binary >= MIN_VERSION:
            return "ok", f"ollama {shown(self.binary)}"
        old = self.binary
        status, detail = self.install("upgrade")
        if status != "done":
            if status == "failed":
                detail = f"ollama {shown(old)} is older than {shown(MIN_VERSION)}; {detail}"
            return status, detail
        self.binary = self.read_binary_version()
        if self.binary is None or self.binary < MIN_VERSION:
            return "failed", (f"{detail}, but ollama is {shown(self.binary)}, "
                              f"still older than {shown(MIN_VERSION)}")
        return "done", f"{detail}: ollama {shown(old)} -> {shown(self.binary)}"

    def step_server(self) -> tuple[str, str]:
        if not self.managed:
            return self.unmanaged()
        running = self.server_version()
        url = judge.shown_url(self.config.url)
        if running is not None and running >= self.needed():
            self.server_up = True
            return "ok", f"ollama {shown(running)} is running at {url}"
        if self.dry and not self.which("ollama"):
            return "skipped", "dry run: ollama isn't installed yet"
        service = self.brew_service()
        state = read_state(self.home)
        recorded_brew = state is not None and state.get("method") == "brew"
        users_service = service not in (None, "", "none", "stopped") and not recorded_brew
        yours = (f"the Homebrew ollama service is {service} and quasar didn't start it; "
                 "restart it yourself: brew services restart ollama")
        if running is None:
            if users_service:
                return "failed", f"{url} didn't answer, but {yours}"
            if service is not None:
                verb = "restart" if recorded_brew else "start"
                action = f"brew services {verb} ollama"
                if self.dry:
                    self.acting = True
                    return "skipped", f"dry run: would run {action}"
                self.check_stop()
                code, out = self.brew_services(verb)
                if code != 0:
                    return "failed", f"{action} exited {code}: {last_line(out)}"
            else:
                action = "ollama serve"
                if self.dry:
                    self.acting = True
                    return "skipped", f"dry run: would start {action}"
                self.check_stop()
                self.start_serve()
            reason = "wasn't running"
        else:
            reason = f"ollama {shown(running)} was running, older than {shown(self.needed())}"
            if users_service:
                return "failed", f"{reason}, but {yours}"
            if recorded_brew and service is not None:
                action = "brew services restart ollama"
                if self.dry:
                    self.acting = True
                    return "skipped", f"dry run: {reason}; would run {action}"
                self.check_stop()
                code, out = self.brew_services("restart")
                if code != 0:
                    return "failed", f"{action} exited {code}: {last_line(out)}"
            elif state is not None and state.get("method") == "serve" and isinstance(state.get("pid"), int) \
                    and is_ollama_process(state["pid"], self.env):
                action = f"stopped ollama serve (pid {state['pid']}) and started it again"
                if self.dry:
                    self.acting = True
                    return "skipped", f"dry run: {reason}; would stop it (pid {state['pid']}) and start ollama serve"
                self.check_stop()
                terminate(state["pid"], self.env)
                self.start_serve()
            else:
                return "failed", (f"{reason}, and quasar didn't start it; restart that Ollama "
                                  "server yourself")
        version = self.wait_for_server()
        if version is None:
            return "failed", (f"ran {action}, but {url} didn't answer with ollama "
                              f"{shown(self.needed())} or later within {self.wait:g} s "
                              f"(log: {self.home / LOG_FILE})")
        self.server_up = True
        return "done", f"{reason}; ran {action}: ollama {shown(version)} at {url}"

    def model_names(self) -> list[str] | None:
        data = self.get("/api/tags")
        if data is None or not isinstance(data.get("models"), list):
            return None
        return [str(m.get("name", "")) for m in data["models"] if isinstance(m, dict)]

    def pull(self, model: str) -> int:
        """`ollama pull`, passing its output through with at most one progress
        line per 10% for each thing it pulls."""
        proc = subprocess.Popen([self.which("ollama") or "ollama", "pull", model],
                                env=self.command_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        shown_decile: dict[str, int] = {}
        previous = None
        buffer = b""

        def emit(raw: bytes) -> None:
            nonlocal previous
            line = ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip()
            if not line:
                return
            match = PERCENT_RE.search(line)
            if match:
                key = line[:match.start()]
                decile = int(match.group(1)) // 10
                if decile <= shown_decile.get(key, -1):
                    return
                shown_decile[key] = decile
            elif line == previous:
                return
            previous = line
            self.out(f"  {line}")

        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                break
            buffer += chunk
            *lines, buffer = re.split(rb"[\r\n]", buffer)
            for raw in lines:
                emit(raw)
        emit(buffer)
        return proc.wait()

    def step_model(self) -> tuple[str, str]:
        if not self.managed:
            return self.unmanaged()
        model = self.config.model
        if not self.server_up:
            return "skipped", "dry run: the server isn't running yet"
        names = self.model_names()
        if names is None:
            return "failed", f"can't list the models at {judge.shown_url(self.config.url)}/api/tags"
        if model_present(model, names):
            return "ok", f"{model} is pulled"
        if self.dry:
            self.acting = True
            return "skipped", f"dry run: would run ollama pull {model}"
        code = self.pull(model)
        if code != 0:
            return "failed", f"ollama pull {model} exited {code}"
        names = self.model_names()
        if names is None or not model_present(model, names):
            return "failed", f"ollama pull {model} finished, but the server doesn't list {model}"
        return "done", f"ran ollama pull {model}"

    def step_probe(self) -> tuple[str, str]:
        if self.dry and self.acting:
            return "skipped", "dry run: would run the probe once the steps above are done"
        try:
            answers = judge.ask(self.config, judge.PROBE_STATE, [judge.probe_question()])
        except judge.JudgeUnavailable as e:
            return "failed", f"judge unavailable: {e}"
        p_yes = answers.values[judge.PROBE_ID]
        if p_yes >= 0.5:
            return "failed", (f"{answers.model} believed the claim over the receipts "
                              f"(P(yes) {p_yes:.3f}); it is not usable as a judge")
        self.probe_passed = True
        return "ok", f"{answers.model} answered the probe correctly (P(yes) {p_yes:.3f})"

    def is_off(self) -> bool:
        """The fast judge is opt-in: with no judge.json and no
        QUASAR_JUDGE_URL, setup does nothing unless asked to --enable it."""
        return (not self.enable and not (self.home / judge.CONFIG_FILE).exists()
                and not self.env.get(judge.KEYS["url"][0]))

    def main(self) -> int:
        if self.is_off():
            self.out("setup: config: skipped: the fast judge is off (opt-in); "
                     "run quasar judge-setup --enable to turn it on")
            return 0
        steps = [("config", self.step_config), ("binary", self.step_binary),
                 ("version", self.step_version), ("server", self.step_server),
                 ("model", self.step_model), ("probe", self.step_probe)]
        try:
            for name, step in steps:
                if name == "probe":
                    self.check_stop()
                status, detail = step()
                if status == "failed":
                    self.check_stop()
                self.out(f"setup: {name}: {status}: {detail}")
                if status == "failed":
                    return 1
        except StopRequested:
            self.out("setup: stopped: judge-stop ran during setup")
            self.release()
            return 1
        return 0 if self.probe_passed else 1


def setup(home: Path, env: Mapping[str, str], dry_run: bool = False,
          out: Callable[[str], None] = print, enable: bool = False) -> int:
    """judge-setup: exit 0 when the final probe passes or the judge is off
    (not configured and not --enable), 1 otherwise."""
    return Setup(home, env, dry_run, out, enable).main()


# --------------------------------------------------------------------------
# judge-stop
# --------------------------------------------------------------------------

def stop(home: Path, env: Mapping[str, str], out: Callable[[str], None] = print) -> None:
    """judge-stop: with a managed config, touch the stop marker, unload the
    model, and stop the server if judge-setup started it. Never raises."""
    home = Path(home)
    try:
        config = judge.load_config(home, env)
    except ValueError as e:
        out(f"stop: invalid config: {e}")
        return
    if not is_managed(config):
        out("stop: skipped: no managed judge config; nothing to stop")
        return
    try:
        home.mkdir(parents=True, exist_ok=True)
        (home / STOP_MARKER).touch()
        out(f"stop: marker: done: touched {home / STOP_MARKER}")
    except OSError as e:
        out(f"stop: marker: failed: {e}")
    helper = Setup(home, env, dry_run=False, out=out)
    helper.config = config
    if helper.which("ollama"):
        code, text = helper.run("ollama", "stop", config.model)
        if code == 0:
            out(f"stop: unload: done: ran ollama stop {config.model}")
        else:
            out(f"stop: unload: skipped: ollama stop {config.model} exited {code}: {last_line(text)}")
    else:
        out("stop: unload: skipped: ollama isn't on PATH")
    state_path = home / STATE_FILE
    state = read_state(home)
    if state is None:
        if state_path.exists():
            state_path.unlink(missing_ok=True)
            out(f"stop: server: skipped: {state_path} doesn't say quasar started it; removed it")
        else:
            out("stop: server: skipped: quasar didn't start it")
        return
    method, pid = state.get("method"), state.get("pid")
    if method == "brew":
        code, text = helper.run("brew", "services", "stop", "ollama")
        if code == 0:
            out("stop: server: done: ran brew services stop ollama")
        else:
            out(f"stop: server: failed: brew services stop ollama exited {code}: {last_line(text)}")
    elif method == "serve" and isinstance(pid, int) and not isinstance(pid, bool):
        if is_ollama_process(pid, env):
            try:
                terminate(pid, env)
            except PermissionError as e:
                out(f"stop: server: failed: can't stop ollama serve (pid {pid}): {e}; kept {state_path}")
                return
            out(f"stop: server: done: stopped ollama serve (pid {pid})")
        else:
            out(f"stop: server: skipped: pid {pid} is no longer an ollama process; killed nothing")
    else:
        out(f"stop: server: skipped: {state_path} names no server quasar can stop")
    state_path.unlink(missing_ok=True)
