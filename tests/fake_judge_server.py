#!/usr/bin/env python3
"""A fake Jev-compatible decision server for tests: `POST /v1/systemone`.

In a test:

    with FakeJudge(answers={"q1": noul(0.9)}, usage=True) as fake:
        config = ...(url=fake.url)
        ...
        fake.requests   # [{"method", "path", "headers", "body"}, ...]

Run as a script, `--demo` runs `quasar.py judge-probe` against it, and
`--demo-verdict` runs `quasar.py judge` on a throwaway phase whose report
claims tests the diff doesn't add, `--demo-questions` shows the questions
`judge` asks about a phase whose diff changes a test file, and `--demo-report`
runs `quasar.py judge-report` on records written for a throwaway nebula.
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
    sys.path.insert(0, str(ROOT / "scripts"))
    import judge
    print("Questions the fake server received, in order (each after the shared preface):")
    for qid, question in fake.requests[0]["body"]["questions"].items():
        text = question["instructions"]
        print(f"  {qid} ({question['type']}): {text.removeprefix(judge.PREFACE)}")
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
    import judge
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


DEMOS = {
    "--demo": demo,
    "--demo-verdict": demo_verdict,
    "--demo-questions": demo_questions,
    "--demo-report": demo_report,
}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in DEMOS:
        print(f"usage: fake_judge_server.py {{{','.join(DEMOS)}}}", file=sys.stderr)
        return 2
    return DEMOS[argv[0]]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
