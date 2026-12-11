#!/usr/bin/env python3
"""A fake Jev-compatible decision server for tests: `POST /v1/systemone`.

In a test:

    with FakeJudge(answers={"q1": noul(0.9)}, usage=True) as fake:
        config = ...(url=fake.url)
        ...
        fake.requests   # [{"method", "path", "headers", "body"}, ...]

It answers `/v1/systemone` also when asked as an HTTP proxy, with an absolute URI
as the path (`POST http://judge.invalid/v1/systemone`); `path` records it as sent.

It also serves Ollama's `GET /api/version` and `GET /api/tags` from the state
files of a `FakeOllama` machine (`ollama_dir`), for judge-setup tests.

Run as a script, `--demo` runs `quasar.py judge-probe` against it,
`--demo-verdict` runs `quasar.py judge` on a throwaway phase whose report
claims tests the diff doesn't add, `--demo-questions` shows the questions
`judge` asks about a phase whose diff changes a test file, `--demo-report`
runs `quasar.py judge-report` on records written for a throwaway nebula,
`--demo-setup` runs `quasar.py judge-setup` and `judge-stop` on fake machines, and
`--demo-page` prints the fast judge's sections of a throwaway nebula's review page.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
QUASAR = ROOT / "scripts" / "quasar.py"
sys.path.insert(0, str(ROOT / "scripts"))
from quasar_core.view import LoopbackServer  # noqa: E402  (no 35s reverse DNS lookup on bind)


def noul(p: float) -> dict:
    return {"type": "noul", "noul": p}


def choice(probabilities: dict[str, float]) -> dict:
    best = max(probabilities, key=probabilities.get)
    return {"type": "choice", "choice": best, "probabilities": dict(probabilities),
            "confidence": probabilities[best]}


def judge_env(**judge_vars: str) -> dict[str, str]:
    """os.environ without any QUASAR_JUDGE_* variable, plus the ones given."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("QUASAR_JUDGE_")}
    return {**env, **judge_vars}


class FakeJudge:
    """The server's behaviour lives in these attributes; a test may change them
    between requests.

    answers:  question id -> answer object, returned as is.
    defaults: question type -> answer object for questions not in `answers`;
              a choice question with no default gets equal probabilities.
    usage:    send a usage block (input_tokens = `input_tokens`).
    status, detail: answer every request with this HTTP status and {"detail": detail}.
    not_json: answer 200 with a body that isn't JSON.
    missing:  question ids to leave out of the answers.
    delay:    seconds to wait before answering.
    ollama_dir: a FakeOllama machine's folder, whose state files the Ollama
              routes (GET_ROUTES) read on every request.
    """

    def __init__(self, answers=None, defaults=None, usage=False, input_tokens=1234,
                 model="fake-nimble", status=None, detail=None, not_json=False,
                 missing=(), delay=0.0, ollama_dir=None):
        self.answers = dict(answers or {})
        self.defaults = {"noul": noul(0.5), **(defaults or {})}
        self.usage = usage
        self.input_tokens = input_tokens
        self.model = model
        self.status = status
        self.detail = detail
        self.not_json = not_json
        self.missing = set(missing)
        self.delay = delay
        self.ollama_dir = Path(ollama_dir) if ollama_dir is not None else None
        self.requests: list[dict] = []
        self._stopping = threading.Event()
        self._server = LoopbackServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.05}, daemon=True)
        self.url = f"http://127.0.0.1:{self._server.server_port}"

    def start(self) -> "FakeJudge":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stopping.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def __enter__(self) -> "FakeJudge":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def answer(self, qid: str, question: dict) -> dict:
        if qid in self.answers:
            return self.answers[qid]
        kind = question.get("type")
        if kind in self.defaults:
            return self.defaults[kind]
        options = list(question.get("criteria") or {})
        return choice({o: 1 / len(options) for o in options}) if options else {"type": kind}

    def respond(self, body) -> tuple[int, dict, bytes]:
        if self.status is not None:
            headers = {"Retry-After": "5"} if self.status == 503 else {}
            return self.status, headers, json.dumps({"detail": self.detail}).encode()
        if self.not_json:
            return 200, {}, b"<html>not json</html>"
        questions = body.get("questions", {}) if isinstance(body, dict) else {}
        answers = {qid: self.answer(qid, q) for qid, q in questions.items() if qid not in self.missing}
        out = {"model": self.model, "answers": answers, "prompt_eval_cached_count": 0}
        if self.usage:
            out["usage"] = {"input_tokens": self.input_tokens, "output_tokens": len(answers)}
        return 200, {}, json.dumps(out).encode()

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _record(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw.decode("utf-8", "replace")
                fake.requests.append({"method": self.command, "path": self.path,
                                      "headers": dict(self.headers), "body": body})
                return body

            def _send(self, status, headers, data):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass   # the client gave up (a timeout test)

            def do_GET(self):
                self._record()
                route = GET_ROUTES.get(self.path)
                self._send(*(route(fake) if route else (404, {}, b'{"detail": "Not Found"}')))

            def do_POST(self):
                body = self._record()
                if urlsplit(self.path).path != "/v1/systemone":
                    self._send(404, {}, b'{"detail": "Not Found"}')
                    return
                if fake.delay and fake._stopping.wait(fake.delay):
                    return
                self._send(*fake.respond(body))

        return Handler


# --------------------------------------------------------------------------
# Ollama's management routes, read from a FakeOllama machine's state files
# --------------------------------------------------------------------------

SERVER_DOWN = (503, {}, b'{"detail": "fake ollama server is down"}')


def api_version(fake: FakeJudge) -> tuple[int, dict, bytes]:
    machine = fake.ollama_dir
    if machine is None or (machine / "server-down").exists():
        return SERVER_DOWN
    version = (machine / "server-version").read_text().strip()
    return 200, {}, json.dumps({"version": version}).encode()


def api_tags(fake: FakeJudge) -> tuple[int, dict, bytes]:
    machine = fake.ollama_dir
    if machine is None or (machine / "server-down").exists():
        return SERVER_DOWN
    names = (machine / "models").read_text().split()
    return 200, {}, json.dumps({"models": [{"name": n, "model": n} for n in names]}).encode()


GET_ROUTES = {
    "/api/version": api_version,
    "/api/tags": api_tags,
}


# --------------------------------------------------------------------------
# A fake machine for judge-setup: fake ollama, brew, sudo and curl
# --------------------------------------------------------------------------

# The four fakes are written once per process (fake_scripts()) and each machine's
# bin/ links to them, so each finds its machine from the path it was run by:
# $0 is <machine>/bin/<name>, never the shared script. That holds because
# judge_setup.py runs each command by its bin/ path (shutil.which on PATH) and
# nothing resolves the links; resolving them would point every fake at the
# shared folder.

FAKE_OLLAMA = r"""#!/bin/sh
D=${0%/bin/*}
echo "ollama $*" >> "$D/commands.log"
case "$1" in
--version)
  if [ -e "$D/server-down" ]; then
    echo "Warning: could not connect to a running Ollama instance"
    echo "Warning: client version is $(cat "$D/binary-version")"
  else
    echo "ollama version is $(cat "$D/server-version")"
    if [ "$(cat "$D/server-version")" != "$(cat "$D/binary-version")" ]; then
      echo "Warning: client version is $(cat "$D/binary-version")"
    fi
  fi ;;
serve)
  cp "$D/binary-version" "$D/server-version"
  rm -f "$D/server-down"
  echo $$ > "$D/serve-pid"
  exec "$D/libexec/ollama" 600 ;;
pull)
  # Like a real pull, it fails once its server is down: server-down appears,
  # or the `ollama serve` running when it began ends (a zombie has ended).
  running() { ps -p "$1" -o stat= | grep -qv '^Z'; }
  serve=$(cat "$D/serve-pid" 2>/dev/null)
  [ -n "$serve" ] && running "$serve" || serve=
  for p in 0 5 10 15 20 25 30 35 40 45 50 55 60 65 70 75 80 85 90 95 100; do
    if [ -e "$D/server-down" ] || { [ -n "$serve" ] && ! running "$serve"; }; then
      printf '\nError: could not connect to ollama server\n'; exit 1
    fi
    printf 'pulling 8a1f: %s%%\r' "$p"
    sleep "$(cat "$D/pull-delay")"
  done
  printf '\nverifying sha256 digest\nwriting manifest\nsuccess\n'
  case "$2" in *:*) echo "$2" ;; *) echo "$2:latest" ;; esac >> "$D/models" ;;
stop)
  if [ -e "$D/server-down" ]; then echo "Error: could not connect to ollama server"; exit 1; fi ;;
*)
  echo "fake ollama: unknown command $1" >&2; exit 2 ;;
esac
"""

FAKE_BREW = r"""#!/bin/sh
D=${0%/bin/*}
echo "brew $*" >> "$D/commands.log"
case "$1 $2 $3" in
"install ollama "|"upgrade ollama ")
  ln -sf "$D/ollama.fake" "$D/bin/ollama"
  cp "$D/new-version" "$D/binary-version"
  [ -e "$D/brew-service" ] || echo none > "$D/brew-service" ;;
"services list ")
  echo "Name   Status  User File"
  if [ -e "$D/brew-service" ]; then
    echo "ollama $(cat "$D/brew-service") user ~/Library/LaunchAgents/homebrew.mxcl.ollama.plist"
  fi ;;
"services start ollama"|"services restart ollama")
  cp "$D/binary-version" "$D/server-version"
  rm -f "$D/server-down"
  echo started > "$D/brew-service" ;;
"services stop ollama")
  touch "$D/server-down"
  echo none > "$D/brew-service" ;;
*)
  echo "fake brew: unknown command $*" >&2; exit 1 ;;
esac
"""

FAKE_SUDO = r"""#!/bin/sh
D=${0%/bin/*}
echo "sudo $*" >> "$D/commands.log"
[ -e "$D/sudo-ok" ]
"""

FAKE_CURL = r"""#!/bin/sh
D=${0%/bin/*}
echo "curl $*" >> "$D/commands.log"
cat "$D/install.sh"
"""

FAKE_INSTALLER = r"""D='{dir}'
echo "install.sh" >> "$D/commands.log"
ln -sf "$D/ollama.fake" "$D/bin/ollama"
cp "$D/new-version" "$D/binary-version"
"""

_scripts: Path | None = None


def fake_scripts() -> Path:
    """The folder of the fake `ollama`, `brew`, `sudo` and `curl`, written once
    per process and removed when it exits. macOS checks each newly written
    executable the first time it runs, about 0.15s, so machines link to these
    rather than writing their own. They are read-only, so a test can't write
    through a machine's link into them."""
    global _scripts
    if _scripts is None:
        folder = Path(tempfile.mkdtemp(prefix="fake-ollama-"))
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        for name, text in (("ollama", FAKE_OLLAMA), ("brew", FAKE_BREW),
                           ("sudo", FAKE_SUDO), ("curl", FAKE_CURL)):
            (folder / name).write_text(text)
            (folder / name).chmod(0o555)
        _scripts = folder
    return _scripts


class FakeOllama:
    """A machine for judge-setup, in a folder: fake `ollama` (if installed),
    `brew` (if Homebrew is), `sudo` and `curl` in bin/, and the state files
    they and FakeJudge's Ollama routes share. Every fake logs its arguments to
    commands.log. `sudo` and `curl` are always fakes, so the real ones in
    /usr/bin are never reached. The fakes in bin/ are links to fake_scripts();
    installing Ollama links bin/ollama to ollama.fake, itself such a link.

    ollama:   installed binary version, or None for no Ollama.
    server:   running server version, or None when it is down.
    brew:     Homebrew is installed. brew_service: the `brew services list`
              status of ollama ("started", "none"), or None for no line.
    sudo:     `sudo -n true` succeeds.
    models:   names /api/tags lists. new_version: what installing or
              upgrading gives. pull_delay: seconds per 5% of a pull.
    """

    def __init__(self, folder, ollama=None, server=None, brew=False, brew_service=None,
                 sudo=False, models=(), new_version="0.40.19", pull_delay=0.0):
        self.dir = Path(folder)
        self.bin = self.dir / "bin"
        self.home = self.dir / "home"
        for d in (self.bin, self.home, self.dir / "libexec"):
            d.mkdir(parents=True, exist_ok=True)
        # `ollama serve` becomes a sleep whose process name is ollama, as ps shows it.
        # macOS names a process after its binary, so a symlink to BSD sleep works.
        # Linux names a shebang script after the script itself, and a symlink
        # would not work there: uutils sleep (Ubuntu 26.04+) is a multi-call
        # binary that exits 1 when called as "ollama".
        fake_serve = self.dir / "libexec" / "ollama"
        if sys.platform == "darwin":
            fake_serve.symlink_to(shutil.which("sleep", path="/bin:/usr/bin"))
        else:
            fake_serve.write_text(f"#!{sys.executable}\nimport sys, time\n"
                                  "time.sleep(float(sys.argv[1]))\n")
            fake_serve.chmod(0o755)
        (self.dir / "ollama.fake").symlink_to(fake_scripts() / "ollama")
        self.write("install.sh", FAKE_INSTALLER)
        self.write("commands.log", "")
        self.write("new-version", new_version + "\n")
        self.write("pull-delay", f"{pull_delay}\n")
        self.write("models", "".join(m + "\n" for m in models))
        self.write("binary-version", (ollama or "0.0.0") + "\n")
        self.write("server-version", (server or "0.0.0") + "\n")
        if server is None:
            self.write("server-down", "")
        if brew_service is not None:
            self.write("brew-service", brew_service + "\n")
        if sudo:
            self.write("sudo-ok", "")
        for name, present in (("ollama", ollama is not None), ("brew", brew),
                              ("sudo", True), ("curl", True)):
            if present:
                (self.bin / name).symlink_to(fake_scripts() / name)

    def write(self, name: str, text: str) -> None:
        (self.dir / name).write_text(text.replace("{dir}", str(self.dir)))

    def env(self, platform: str, url: str | None = None, wait: float = 5.0) -> dict[str, str]:
        """The environment to run quasar.py in: no QUASAR_JUDGE_* but these,
        PATH = the fakes plus /usr/bin:/bin, and this machine's QUASAR_HOME."""
        extra = {"QUASAR_JUDGE_PLATFORM": platform, "QUASAR_JUDGE_SETUP_WAIT": str(wait)}
        if url is not None:
            extra["QUASAR_JUDGE_URL"] = url
        env = {k: v for k, v in judge_env(**extra).items() if k != "OLLAMA_HOST"}
        return {**env, "PATH": f"{self.bin}:/usr/bin:/bin", "QUASAR_HOME": str(self.home)}

    def commands(self) -> list[str]:
        return (self.dir / "commands.log").read_text().splitlines()

    def serve_pid(self) -> int | None:
        path = self.dir / "serve-pid"
        return int(path.read_text()) if path.exists() else None

    def cleanup(self) -> None:
        """Kill a fake `ollama serve` left running."""
        pid = self.serve_pid()
        if pid is not None:
            try:
                os.kill(pid, 9)
            except (ProcessLookupError, PermissionError):
                pass


def run_quasar(args: list[str], env: dict[str, str], timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(QUASAR), *args], env=env, cwd=env["QUASAR_HOME"],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def demo() -> int:
    """Run `quasar.py judge-probe` against a fake server that answers the probe right."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from quasar_core import judge
    with FakeJudge(answers={judge.PROBE_ID: noul(0.02)}, usage=True, input_tokens=1496) as fake, \
            tempfile.TemporaryDirectory() as home:
        env = {**judge_env(QUASAR_JUDGE_URL=fake.url), "QUASAR_HOME": home}
        run = subprocess.run([sys.executable, str(QUASAR), "judge-probe"], env=env, cwd=home,
                             stdin=subprocess.DEVNULL, capture_output=True, text=True)
    print(f"$ QUASAR_JUDGE_URL={fake.url} quasar.py judge-probe")
    sys.stdout.write(run.stdout + run.stderr)
    print(f"exit status {run.returncode}")
    return run.returncode


VERDICT_NEBULA = """\
---
title: Demo nebula for the fast judge
---
## Goal
Show the fast judge catching a report that claims more than the diff does.
"""

VERDICT_PHASE = """\
---
id: greet
title: Add a greeting
depends_on: []
proof:
  - python3 greet.py
---
## Goal
`greet.py` prints a greeting.

## Done when
- `python3 greet.py` prints `hello`.
- A test covers the greeting.

## Out of scope
Anything else.
"""

VERDICT_NOTES = """\
READY 0000000000000000000000000000000000000000
Handoff: greet.py prints hello.
Notes: Added tests/test_greet.py, which covers the greeting.
"""


def judge_demo_phase(fake: FakeJudge, phase_md: str, files: dict[str, str],
                     notes: str) -> tuple[subprocess.CompletedProcess, str, str]:
    """In a throwaway repository, start the phase `phase_md` describes (its id is
    `greet`), commit `files` on its branch, check it and run `quasar.py judge` on
    that commit against `fake`. Returns (the judge run, the commit, the record line)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, home = Path(tmp) / "repo", Path(tmp) / "home"
        repo.mkdir()
        env = {**judge_env(QUASAR_JUDGE_URL=fake.url), "QUASAR_HOME": str(home)}

        def run(*argv, cwd=repo):
            return subprocess.run(list(argv), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True)

        def quasar(*argv):
            done = run(sys.executable, str(QUASAR), *argv)
            if done.returncode:
                raise SystemExit(f"quasar.py {' '.join(argv)} failed:\n{done.stdout}{done.stderr}")
            return done

        def commit(cwd, contents, message):
            for name, text in contents.items():
                (cwd / name).parent.mkdir(parents=True, exist_ok=True)
                (cwd / name).write_text(text)
            for argv in (["git", "add", *contents], ["git", "commit", "-qm", message]):
                if run(*argv, cwd=cwd).returncode:
                    raise SystemExit(f"{' '.join(argv)} failed")

        for argv in (["git", "init", "-q", "-b", "main"],
                     ["git", "config", "user.email", "demo@example.com"],
                     ["git", "config", "user.name", "Demo"]):
            run(*argv)
        commit(repo, {"README.md": "demo\n"}, "init")
        neb = Path(quasar("dir", "demo").stdout.strip())
        (neb / "nebula.md").write_text(VERDICT_NEBULA)
        (neb / "phases" / "01-greet.md").write_text(phase_md)
        worktree = Path(json.loads(quasar("start", "demo", "greet").stdout)["worktree"])
        commit(worktree, files, "Do the phase")
        quasar("check", "demo", "greet")
        sha = run("git", "rev-parse", "HEAD", cwd=worktree).stdout.strip()
        notes_file = Path(tmp) / "ready.txt"
        notes_file.write_text(notes)
        judged = run(sys.executable, str(QUASAR), "judge", "demo", "greet", sha, "--notes", str(notes_file))
        record = (neb / "judgements" / "greet.jsonl").read_text()
    return judged, sha, record


def demo_verdict() -> int:
    """Run `quasar.py judge` on a phase whose coder report claims tests the diff
    doesn't add, against a fake server that sees through the claim."""
    answers = {"claims_backed": noul(0.03),
               "verdict": choice({"accept": 0.02, "redo": 0.90, "stop": 0.08})}
    with FakeJudge(answers=answers, defaults={"noul": noul(0.95)}, usage=True,
                   input_tokens=2210) as fake:
        judged, sha, record = judge_demo_phase(fake, VERDICT_PHASE, {"greet.py": 'print("hello")\n'},
                                               VERDICT_NOTES)
    state = fake.requests[0]["body"]["state"]
    print("Section headings of the state the fake server received, in order:")
    for line in state.splitlines():
        if line.startswith("## "):
            print(f"  {line}")
    print(f"\n$ quasar.py judge demo greet {sha[:10]} --notes ready.txt")
    sys.stdout.write(judged.stdout + judged.stderr)
    print(f"exit status {judged.returncode}")
    print("\nAppended to judgements/greet.jsonl:")
    print(json.dumps(json.loads(record), indent=2))
    return judged.returncode


QUESTIONS_PHASE = """\
---
id: greet
title: Add a greeting and its test
depends_on: []
proof:
  - python3 greet.py
  - python3 tests/test_greet.py
---
## Goal
`greet.py` prints a greeting, and the README says how to run it.

## Done when
- `python3 greet.py` prints `hello`.
- `tests/test_greet.py` checks the greeting and runs in the proof, so a
  wrong greeting fails the phase.
- The README says how to run the greeting:
  - the command, `python3 greet.py`.

## Out of scope
Anything else.
"""

QUESTIONS_FILES = {
    "greet.py": 'print("hello")\n',
    "tests/test_greet.py": ("import pathlib, subprocess, sys\n"
                            "script = pathlib.Path(__file__).resolve().parent.parent / 'greet.py'\n"
                            "out = subprocess.run([sys.executable, str(script)], capture_output=True,"
                            " text=True).stdout\n"
                            "assert out == 'hello\\n', out\n"
                            "print('test_greet: ok')\n"),
    "README.md": "demo\n\nRun `python3 greet.py` to print a greeting.\n",
}

QUESTIONS_NOTES = """\
READY 0000000000000000000000000000000000000000
Handoff: greet.py prints hello; tests/test_greet.py checks it; the README says how to run it.
Notes: none
"""


def demo_questions() -> int:
    """Run `quasar.py judge` on a phase with three Done when items whose diff changes
    a test file, a Python file and the README, and show the questions it asked."""
    with FakeJudge(answers={"verdict": choice({"accept": 0.85, "redo": 0.13, "stop": 0.02})},
                   defaults={"noul": noul(0.9)}, usage=True, input_tokens=3105) as fake:
        judged, sha, record = judge_demo_phase(fake, QUESTIONS_PHASE, QUESTIONS_FILES, QUESTIONS_NOTES)
    body = fake.requests[0]["body"]
    state = body["state"]
    print("The state the fake server received starts with the preface for every question:")
    print(f"  {state.splitlines()[0]}")
    print("and numbers the Done when items the done_N questions refer to:")
    done_when = state[state.index("## Done when\n"):state.index("\n\n## Out of scope")]
    print("".join(f"  {line}\n" for line in done_when.splitlines()), end="")
    print("Questions it received, in order:")
    for qid, question in body["questions"].items():
        print(f"  {qid} ({question['type']}): {question['instructions']}")
    print(f"\n$ quasar.py judge demo greet {sha[:10]} --notes ready.txt")
    sys.stdout.write(judged.stdout + judged.stderr)
    print(f"exit status {judged.returncode}")
    data = json.loads(record)
    print("\nThe record's answers (p(yes) per yes/no question):")
    print(json.dumps(data["answers"], indent=2))
    print(f"The record's facts: tests_changed={data['facts']['tests_changed']}, "
          f"done_when_omitted={data['facts']['done_when_omitted']}")
    return judged.returncode


def judge_line(sha: str, accept: float, answers: dict[str, float] | None = None,
               latency_ms: int = 100, input_tokens: int | None = 2000, error: str | None = None) -> dict:
    """A `"kind": "judge"` record as `quasar.py judge` appends it, decided with the
    default thresholds. `accept` is p(accept); redo takes the rest. With `error`,
    the record of a judge that could not answer."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from quasar_core import judge
    config = judge.JudgeConfig(url=judge.DEFAULT_URL, model=judge.DEFAULT_MODEL, api_key=None,
                               timeout=judge.DEFAULT_TIMEOUT, accept=judge.DEFAULT_ACCEPT,
                               reject=judge.DEFAULT_REJECT, max_chars=judge.DEFAULT_MAX_CHARS,
                               source="defaults")
    record = {"kind": "judge", "sha": sha, "at": "2026-12-02T10:00:00+00:00", "model": "nimble",
              "decision": "unsure", "verdict_decision": "unsure", "vetoed_by": [], "verdict": {},
              "answers": {}, "facts": {}, "trimmed": False, "input_tokens": None,
              "latency_ms": latency_ms, "error": error}
    if error is None:
        answers = {q.id: 0.9 for q in judge.BASE_QUESTIONS} | (answers or {})
        verdict = {"accept": accept, "redo": round(1 - accept, 4), "stop": 0.0}
        record.update(decision=judge.decide(verdict, answers, config),
                      verdict_decision=judge.verdict_decision(verdict, config),
                      vetoed_by=judge.vetoes(answers, config), verdict=verdict, answers=answers,
                      input_tokens=input_tokens)
    return record


def review_line(sha: str, verdict: str) -> dict:
    """A `"kind": "review"` record as `quasar.py review` appends it."""
    return {"kind": "review", "sha": sha, "at": "2026-12-02T10:05:00Z", "verdict": verdict}


def demo_report() -> int:
    """Write judge and review records for a throwaway nebula of two phases, then run
    `quasar.py judge-report` on it."""
    records = {
        "greet": [
            judge_line("a1" * 20, 0.92, {"done_evidence": 0.35}, latency_ms=90),
            review_line("a1" * 20, "fail"),
            judge_line("a2" * 20, 0.85, {"claims_backed": 0.97}, latency_ms=110),
            review_line("a2" * 20, "pass"),
        ],
        "farewell": [
            judge_line("b1" * 20, 0.62, {"tests_added": 0.02}, latency_ms=130),
            review_line("b1" * 20, "fail"),
            judge_line("b2" * 20, 0.15, {"proof_shows_goal": 0.3}, latency_ms=150, input_tokens=5210),
            review_line("b2" * 20, "pass"),
            review_line("b3" * 20, "pass"),
            judge_line("b3" * 20, 0.95, latency_ms=95),   # after its review: not paired
            judge_line("b4" * 20, 0.0, latency_ms=60000, error="connection refused: "
                       "http://127.0.0.1:11434/v1/systemone (is the server running?)"),
            review_line("b4" * 20, "pass"),
        ],
    }
    with tempfile.TemporaryDirectory() as tmp:
        repo, home = Path(tmp) / "repo", Path(tmp) / "home"
        repo.mkdir()
        env = {**judge_env(), "QUASAR_HOME": str(home)}

        def run(*argv):
            done = subprocess.run(list(argv), cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True)
            if done.returncode:
                raise SystemExit(f"{' '.join(argv)} failed:\n{done.stdout}{done.stderr}")
            return done

        run("git", "init", "-q", "-b", "main")
        neb = Path(run(sys.executable, str(QUASAR), "dir", "demo").stdout.strip())
        (neb / "judgements").mkdir()
        (neb / "reviews").mkdir()
        (neb / "reviews" / "greet.md").write_text(f"Verdict: fail at {'a1' * 20}\n\nVERDICT: FAIL\n")
        for phase, lines in records.items():
            with open(neb / "judgements" / f"{phase}.jsonl", "w") as f:
                f.writelines(json.dumps(line) + "\n" for line in lines)
        print("Records written to judgements/ (kind, sha, fast decision, p(accept); "
              "or the reviewer's verdict):")
        for phase, lines in records.items():
            for line in lines:
                if line["kind"] == "judge":
                    what = (f"error: {line['error']}" if line["error"] else
                            f"{line['decision']} p(accept)={line['verdict']['accept']:.2f}")
                else:
                    what = line["verdict"]
                print(f"  {phase + '.jsonl':<15} {line['kind']:<6} {line['sha'][:10]}  {what}")
        report = subprocess.run([sys.executable, str(QUASAR), "judge-report", "demo"], cwd=repo,
                                env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    print("\n$ quasar.py judge-report demo")
    sys.stdout.write(report.stdout + report.stderr)
    print(f"exit status {report.returncode}")
    return report.returncode


def demo_setup() -> int:
    """Run `quasar.py judge-setup` on three fake machines, and `judge-stop` after the first."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from quasar_core import judge
    recorded = json.dumps({"started_by": "quasar", "method": "brew", "pid": None,
                           "at": "2026-12-02T10:00:00Z"}) + "\n"
    scenarios = [
        ("Linux, nothing installed, passwordless sudo, no config",
         "linux", dict(sudo=True), False, True, None),
        ("macOS with Homebrew: Ollama 0.40.19 installed, a stale 0.32.15 service an earlier "
         "judge-setup started, no Nimble",
         "darwin", dict(ollama="0.40.19", server="0.32.15", brew=True, brew_service="started"),
         False, False, recorded),
        ("macOS with Homebrew: everything ready, judge.json included",
         "darwin", dict(ollama="0.40.19", server="0.40.19", brew=True, brew_service="started",
                        models=("nimble:latest", "qwen3:8b")), True, False, None),
    ]
    ok = True
    for title, plat, machine_args, configured, then_stop, server_record in scenarios:
        with tempfile.TemporaryDirectory() as tmp:
            def hide(text: str) -> str:
                return text.replace(str(Path(tmp).resolve()), "$TMP").replace(tmp, "$TMP")
            machine = FakeOllama(Path(tmp) / "machine", **machine_args)
            try:
                with FakeJudge(answers={judge.PROBE_ID: noul(0.02)}, usage=True,
                               model="nimble:latest", ollama_dir=machine.dir) as fake:
                    env = machine.env(plat, url=fake.url)
                    if configured:
                        (machine.home / "judge.json").write_text(json.dumps({"url": fake.url}) + "\n")
                    if server_record:
                        (machine.home / "judge-server.json").write_text(server_record)
                    print(f"## {title}")
                    print(f"$ QUASAR_JUDGE_PLATFORM={plat} QUASAR_JUDGE_URL={fake.url} quasar.py judge-setup")
                    commands = []
                    for args in (["judge-setup"], ["judge-stop"]) if then_stop else (["judge-setup"],):
                        if args == ["judge-stop"]:
                            print("$ quasar.py judge-stop")
                        start = len(machine.commands())
                        run = run_quasar(args, env)
                        sys.stdout.write(hide(run.stdout + run.stderr))
                        print(f"exit status {run.returncode}")
                        ok = ok and run.returncode == 0
                        commands.append((args[0], machine.commands()[start:]))
                    for name, ran in commands:
                        print(f"fake commands run by {name}:")
                        for line in ran:
                            print(f"  {hide(line)}")
                    print()
            finally:
                machine.cleanup()
    return 0 if ok else 1


PAGE_NEBULA = """\
---
title: Demo nebula for the fast judge on the review page
---
## Goal
Show each phase's shadow verdict next to the reviewer's.
"""


def page_phase(pid: str, title: str) -> str:
    return (f"---\nid: {pid}\ntitle: {title}\ndepends_on: []\nproof:\n  - python3 {pid}.py\n---\n"
            f"## Goal\n`{pid}.py` prints a line.\n\n## Done when\n- `python3 {pid}.py` prints it.\n")


def demo_page() -> int:
    """Write judge and review records for two phases of a throwaway nebula, one where
    the two judges agree and one where they disagree, and print the fast judge's
    sections of `nebula_page()`."""
    records = {
        "greet": [judge_line("a1" * 20, 0.91), review_line("a1" * 20, "pass")],
        "farewell": [judge_line("b1" * 20, 0.62, {"tests_added": 0.02, "done_evidence": 0.41}),
                     review_line("b1" * 20, "pass")],
    }
    sys.path.insert(0, str(ROOT / "scripts"))
    with tempfile.TemporaryDirectory() as tmp:
        repo, home = Path(tmp) / "repo", Path(tmp) / "home"
        repo.mkdir()
        env = {**judge_env(), "QUASAR_HOME": str(home)}
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, env=env, check=True,
                       stdin=subprocess.DEVNULL, capture_output=True)
        saved_env, saved_cwd = dict(os.environ), os.getcwd()
        os.environ.clear()
        os.environ.update(env)
        os.chdir(repo)
        try:
            from quasar_core import nebula_store
            from quasar_core import review_doc
            neb = nebula_store.Nebula("demo")
            neb.dir.mkdir(parents=True)
            (neb.dir / "nebula.md").write_text(PAGE_NEBULA)
            (neb.dir / "phases").mkdir()
            neb.judgements_dir.mkdir()
            for n, (pid, title) in enumerate((("greet", "Add a greeting"), ("farewell", "Add a farewell")), 1):
                (neb.dir / "phases" / f"{n:02d}-{pid}.md").write_text(page_phase(pid, title))
                with open(neb.judgements_dir / f"{pid}.jsonl", "w") as f:
                    f.writelines(json.dumps(line) + "\n" for line in records[pid])
            sections = [s for s in review_doc.nebula_page(neb)["sections"] if s["id"].endswith("-judge")]
        finally:
            os.chdir(saved_cwd)
            os.environ.clear()
            os.environ.update(saved_env)
    print("Records written to judgements/:")
    for pid, lines in records.items():
        for line in lines:
            what = (f"{line['decision']} p(accept)={line['verdict']['accept']:.2f}"
                    if line["kind"] == "judge" else line["verdict"])
            print(f"  {pid + '.jsonl':<15} {line['kind']:<6} {line['sha'][:10]}  {what}")
    print("\nThe fast judge's sections of nebula_page():")
    print(json.dumps(sections, indent=2, ensure_ascii=False))
    return 0 if len(sections) == len(records) else 1


DEMOS = {
    "--demo": demo,
    "--demo-verdict": demo_verdict,
    "--demo-questions": demo_questions,
    "--demo-report": demo_report,
    "--demo-setup": demo_setup,
    "--demo-page": demo_page,
}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in DEMOS:
        print(f"usage: fake_judge_server.py {{{','.join(DEMOS)}}}", file=sys.stderr)
        return 2
    return DEMOS[argv[0]]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
