#!/usr/bin/env python3
"""A fake Jev-compatible decision server for tests: `POST /v1/systemone`.

In a test:

    with FakeJudge(answers={"q1": noul(0.9)}, usage=True) as fake:
        config = ...(url=fake.url)
        ...
        fake.requests   # [{"method", "path", "headers", "body"}, ...]

Run as a script, `--demo` runs `quasar.py judge-probe` against it, and
`--demo-verdict` runs `quasar.py judge` on a throwaway phase whose report
claims tests the diff doesn't add.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUASAR = ROOT / "scripts" / "quasar.py"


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
    """

    def __init__(self, answers=None, defaults=None, usage=False, input_tokens=1234,
                 model="fake-nimble", status=None, detail=None, not_json=False,
                 missing=(), delay=0.0):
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
        self.requests: list[dict] = []
        self._stopping = threading.Event()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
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
                self._send(404, {}, b'{"detail": "Not Found"}')

            def do_POST(self):
                body = self._record()
                if self.path != "/v1/systemone":
                    self._send(404, {}, b'{"detail": "Not Found"}')
                    return
                if fake.delay and fake._stopping.wait(fake.delay):
                    return
                self._send(*fake.respond(body))

        return Handler


def demo() -> int:
    """Run `quasar.py judge-probe` against a fake server that answers the probe right."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import judge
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


def demo_verdict() -> int:
    """Run `quasar.py judge` on a phase whose coder report claims tests the diff
    doesn't add, against a fake server that sees through the claim."""
    answers = {"claims_backed": noul(0.03),
               "verdict": choice({"accept": 0.02, "redo": 0.90, "stop": 0.08})}
    with FakeJudge(answers=answers, defaults={"noul": noul(0.95)}, usage=True,
                   input_tokens=2210) as fake, tempfile.TemporaryDirectory() as tmp:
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

        def commit(cwd, name, text, message):
            (cwd / name).write_text(text)
            for argv in (["git", "add", name], ["git", "commit", "-qm", message]):
                if run(*argv, cwd=cwd).returncode:
                    raise SystemExit(f"{' '.join(argv)} failed")

        for argv in (["git", "init", "-q", "-b", "main"],
                     ["git", "config", "user.email", "demo@example.com"],
                     ["git", "config", "user.name", "Demo"]):
            run(*argv)
        commit(repo, "README.md", "demo\n", "init")
        neb = Path(quasar("dir", "demo").stdout.strip())
        (neb / "nebula.md").write_text(VERDICT_NEBULA)
        (neb / "phases" / "01-greet.md").write_text(VERDICT_PHASE)
        worktree = Path(json.loads(quasar("start", "demo", "greet").stdout)["worktree"])
        commit(worktree, "greet.py", 'print("hello")\n', "Print a greeting")
        quasar("check", "demo", "greet")
        sha = run("git", "rev-parse", "HEAD", cwd=worktree).stdout.strip()
        notes = Path(tmp) / "ready.txt"
        notes.write_text(VERDICT_NOTES)
        judged = run(sys.executable, str(QUASAR), "judge", "demo", "greet", sha, "--notes", str(notes))
        record = (neb / "judgements" / "greet.jsonl").read_text()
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


DEMOS = {
    "--demo": demo,
    "--demo-verdict": demo_verdict,
}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in DEMOS:
        print(f"usage: fake_judge_server.py {{{','.join(DEMOS)}}}", file=sys.stderr)
        return 2
    return DEMOS[argv[0]]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
