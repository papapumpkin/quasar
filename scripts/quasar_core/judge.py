"""Client for a System One decision model behind Jev's wire API.

One `POST <url>/v1/systemone` sends a document (the state) and a set of typed
questions; the server answers every question with probabilities and never with
text. Used by `quasar.py judge-probe`, and by `quasar.py judge`, which judges a
phase commit from its receipts (spec, facts, proof, diff) and the coder's report.
Only the Python standard library is used.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import ipaddress
import json
import math
import re
import socket
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "nimble"
DEFAULT_TIMEOUT = 60.0
DEFAULT_ACCEPT = 0.30
DEFAULT_REJECT = 0.05
DEFAULT_MAX_CHARS = 18000
DEFAULT_MAX_INPUT_TOKENS = 8192
PROFILES = ("baseline", "typed", "typed_compact")
TYPED_PROFILES = PROFILES[1:]
CONFIG_FILE = "judge.json"
ENDPOINT = "/v1/systemone"
QUESTION_TYPES = ("noul", "choice")
MIN_OPTIONS, MAX_OPTIONS = 2, 26
MAX_RESPONSE_BYTES = 1024 * 1024
DETAIL_CHARS = 300   # server detail text kept in an error message

# key -> (environment variable, kind)
KEYS = {
    "url": ("QUASAR_JUDGE_URL", "string"),
    "model": ("QUASAR_JUDGE_MODEL", "string"),
    "api_key": ("QUASAR_JUDGE_API_KEY", "key"),
    "timeout": ("QUASAR_JUDGE_TIMEOUT", "number"),
    "accept": ("QUASAR_JUDGE_ACCEPT", "number"),
    "reject": ("QUASAR_JUDGE_REJECT", "number"),
    "max_chars": ("QUASAR_JUDGE_MAX_CHARS", "int"),
    "max_input_tokens": ("QUASAR_JUDGE_MAX_INPUT_TOKENS", "int"),
}


class JudgeUnavailable(Exception):
    def __init__(self, message: str, category: str = "unavailable"):
        super().__init__(message)
        self.category = category


@dataclass(frozen=True)
class JudgeConfig:
    url: str
    model: str
    api_key: str | None
    timeout: float
    accept: float
    reject: float
    max_chars: int
    source: str
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS
    # Optional counter for the configured backend's rendered input schema.
    count_input_tokens: Callable[[str], int] | None = None
    reverse_choice_options: bool = False


@dataclass(frozen=True)
class Question:
    id: str
    type: str
    instructions: str
    criteria: dict[str, str] | None = None

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id:
            raise ValueError(f"question id must be a non-empty string, got {self.id!r}")
        if self.type not in QUESTION_TYPES:
            raise ValueError(f"question {self.id!r}: type must be one of "
                             f"{', '.join(QUESTION_TYPES)}, got {self.type!r}")
        if not isinstance(self.instructions, str):
            raise ValueError(f"question {self.id!r}: instructions must be a string")
        criteria = self.criteria
        if criteria is not None and (not isinstance(criteria, dict) or not all(
                isinstance(k, str) and k and isinstance(v, str) for k, v in criteria.items())):
            raise ValueError(f"question {self.id!r}: criteria must map option names to descriptions")
        if self.type == "noul":
            extra = sorted(set(criteria or {}) - {"true", "false"})
            if extra:
                raise ValueError(f"question {self.id!r}: noul criteria take only the keys "
                                 f"'true' and 'false', got {', '.join(map(repr, extra))}")
        elif criteria is None or not MIN_OPTIONS <= len(criteria) <= MAX_OPTIONS:
            raise ValueError(f"question {self.id!r}: choice criteria must name "
                             f"{MIN_OPTIONS}-{MAX_OPTIONS} options, got {len(criteria or {})}")

    def wire(self) -> dict:
        body = {"type": self.type, "instructions": self.instructions}
        if self.criteria is not None:
            body["criteria"] = dict(self.criteria)
        return body


@dataclass(frozen=True)
class Answers:
    values: dict[str, float | dict[str, float]]
    input_tokens: int | None
    model: str


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and (isinstance(value, int) or math.isfinite(value))


def _check_value(key: str, value, name: str):
    kind = KEYS[key][1]
    if kind == "string":
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} must be a non-empty string")
        if key == "url":
            try:
                parts = urllib.parse.urlsplit(value)
            except ValueError:
                raise ValueError(f"{name} must be an http:// or https:// URL") from None
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError(f"{name} must be an http:// or https:// URL")
        return value
    if kind == "key":
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"{name} must be a non-empty string or null")
        return value
    if kind == "int":
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"{name} must be an integer")
        return value
    if not _is_number(value):
        raise ValueError(f"{name} must be a number")
    return float(value)


def _parse_env(key: str, raw: str, name: str):
    kind = KEYS[key][1]
    if kind == "number":
        try:
            return float(raw)
        except ValueError:
            raise ValueError(f"{name} must be a number, got {raw!r}") from None
    if kind == "int":
        try:
            return int(raw)
        except ValueError:
            raise ValueError(f"{name} must be an integer, got {raw!r}") from None
    return raw


def shown_url(url: str) -> str:
    """The URL without any user:password part."""
    parts = urllib.parse.urlsplit(url)
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()


def load_config(home: Path, env: Mapping[str, str]) -> JudgeConfig | None:
    """The judge's configuration: judge.json in `home`, then QUASAR_JUDGE_*
    variables, then defaults. None when neither the file nor QUASAR_JUDGE_URL
    is there: the judge is off."""
    path = Path(home) / CONFIG_FILE
    has_file = path.is_file()
    if not has_file and not env.get(KEYS["url"][0]):
        return None
    values = {"url": DEFAULT_URL, "model": DEFAULT_MODEL, "api_key": None,
              "timeout": DEFAULT_TIMEOUT, "accept": DEFAULT_ACCEPT, "reject": DEFAULT_REJECT,
              "max_chars": DEFAULT_MAX_CHARS, "max_input_tokens": DEFAULT_MAX_INPUT_TOKENS}
    names = {key: f"{path}: key '{key}'" for key in KEYS}
    if has_file:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            raise ValueError(f"{path} is not valid JSON: {e}") from None
        if not isinstance(data, dict):
            raise ValueError(f"{path} must hold a JSON object")
        for key, value in data.items():
            if key not in KEYS:
                raise ValueError(f"{path}: unknown key {key!r} "
                                 f"(known keys: {', '.join(KEYS)})")
            values[key] = _check_value(key, value, names[key])
    from_env = False
    for key, (var, _kind) in KEYS.items():
        raw = env.get(var)
        if raw:
            names[key] = var
            values[key] = _check_value(key, _parse_env(key, raw, var), var)
            from_env = True
    if values["timeout"] <= 0:
        raise ValueError(f"{names['timeout']} must be greater than 0")
    if values["max_chars"] <= 0:
        raise ValueError(f"{names['max_chars']} must be greater than 0")
    if values["max_input_tokens"] <= 0:
        raise ValueError(f"{names['max_input_tokens']} must be greater than 0")
    if not 0 <= values["reject"] <= 1:
        raise ValueError(f"{names['reject']} must be between 0 and 1")
    if not 0 <= values["accept"] <= 1:
        raise ValueError(f"{names['accept']} must be between 0 and 1")
    if values["reject"] > values["accept"]:
        raise ValueError(f"{names['reject']} ({values['reject']}) must not be greater than "
                         f"{names['accept']} ({values['accept']})")
    source = "judge.json + env" if has_file and from_env else "judge.json" if has_file else "env"
    return JudgeConfig(source=source, **values)


# --------------------------------------------------------------------------
# Asking
# --------------------------------------------------------------------------

def _one_line(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= DETAIL_CHARS else text[:DETAIL_CHARS] + "..."


def _detail(body: bytes) -> str:
    """The server's explanation from an error body, in one line."""
    text = body.decode("utf-8", "replace")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return _one_line(text) or "no detail"
    if isinstance(data, dict):
        data = data.get("detail", data.get("error", data))
    if isinstance(data, dict):
        data = data.get("message", data)
    if isinstance(data, list):   # a validation list: [{"loc": [...], "msg": "..."}, ...]
        data = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in data)
    return _one_line(data if isinstance(data, str) else json.dumps(data)) or "no detail"


def _probability(value, what: str) -> float:
    if not _is_number(value) or not 0 <= value <= 1:
        raise JudgeUnavailable(f"malformed response: {what} is {value!r}, not a probability in [0, 1]")
    return float(value)


def _read_answer(question: Question, answer) -> float | dict[str, float]:
    qid = question.id
    if not isinstance(answer, dict):
        raise JudgeUnavailable(f"malformed response: the answer to {qid!r} is not an object")
    if answer.get("type") != question.type:
        raise JudgeUnavailable(f"malformed response: the answer to {qid!r} has type "
                               f"{answer.get('type')!r}, but the question is {question.type!r}")
    if question.type == "noul":
        return _probability(answer.get("noul"), f"the noul answer to {qid!r}")
    probabilities = answer.get("probabilities")
    if not isinstance(probabilities, dict):
        raise JudgeUnavailable(f"malformed response: the choice answer to {qid!r} has no probabilities")
    if question.criteria == TYPED_OPTIONS and probabilities.keys() - question.criteria.keys():
        raise JudgeUnavailable("malformed response: unsupported criterion options")
    missing = [option for option in question.criteria if option not in probabilities]
    if missing:
        raise JudgeUnavailable(f"malformed response: the choice answer to {qid!r} has no "
                               f"probability for {', '.join(map(repr, missing))}")
    return {option: _probability(probabilities[option], f"p({option}) for {qid!r}")
            for option in question.criteria}


URI_PATH = re.compile(r"(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*")


def _valid_endpoint(url: str) -> bool:
    """Validate an HTTP base URI before constructing the request target."""
    if not url.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        return (parts.scheme in ("http", "https") and bool(parts.hostname)
                and parts.username is None and port != 0 and not parts.netloc.endswith(":")
                and "?" not in url and "#" not in url and bool(URI_PATH.fullmatch(parts.path)))
    except ValueError:
        return False


def is_loopback(url: str) -> bool:
    """Whether the URL's host is this machine: localhost, 127.0.0.0/8 or ::1."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _connect_loopback(address, deadline):
    host, port = address
    # Resolve localhost without DNS and allow either loopback address family.
    hosts = ("127.0.0.1", "::1") if host == "localhost" else (host,)
    for index, target in enumerate(hosts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        try:
            transport = socket.create_connection((target, port), remaining)
        except OSError:
            if index == len(hosts) - 1:
                raise
            continue

        # HTTPSConnection uses this timeout for its TLS handshake.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            transport.close()
            raise TimeoutError
        transport.settimeout(remaining)
        return transport


@contextmanager
def _open(request: urllib.request.Request, timeout: float):
    """Use the configured endpoint directly on loopback, with an absolute deadline."""
    url = request.full_url
    if not is_loopback(url):
        # The probe carries a fixed synthetic receipt and can also test hosted models.
        with urllib.request.urlopen(request, timeout=timeout) as response:
            yield response
        return

    deadline = time.monotonic() + timeout
    parts = urllib.parse.urlsplit(url)
    connection_type = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(parts.hostname, parts.port, timeout=timeout)
    connection._create_connection = lambda address, *_args: _connect_loopback(address, deadline)
    timer = None
    expired = threading.Event()
    try:
        connection.connect()
        transport = connection.sock

        def expire():
            expired.set()
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        timer = threading.Timer(remaining, expire)
        timer.daemon = True
        timer.start()
        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        connection.request(request.get_method(), path, request.data, dict(request.header_items()))
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                detail = response.read(DETAIL_CHARS * 4)
                raise urllib.error.HTTPError(url, response.status, response.reason,
                                             response.headers, io.BytesIO(detail))
            yield response
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()
        if expired.is_set() or time.monotonic() >= deadline:
            raise TimeoutError

def ask(config: JudgeConfig, state: str, questions: Sequence[Question]) -> Answers:
    """Ask every question about `state` in one request. Raises JudgeUnavailable
    when the server can't be reached, refuses, or answers in the wrong shape."""
    ids = [q.id for q in questions]
    if len(set(ids)) != len(ids):
        raise ValueError(f"question ids must be unique: {', '.join(ids)}")
    if not _valid_endpoint(config.url):
        raise JudgeUnavailable("invalid endpoint", "invalid endpoint")
    url = config.url.rstrip("/") + ENDPOINT
    body = {"model": config.model, "state": state, "questions": {q.id: q.wire() for q in questions}}
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with _open(request, config.timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise JudgeUnavailable("response exceeds size limit", "malformed response")
    except urllib.error.HTTPError as e:
        with e:
            try:
                detail = _detail(e.read(DETAIL_CHARS * 4))
            except (OSError, http.client.HTTPException):
                detail = "no detail"
        raise JudgeUnavailable(f"HTTP {e.code} from {url}: {detail}", "HTTP error") from None
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise JudgeUnavailable(f"timed out after {config.timeout:g} s: {url}", "timeout") from None
        if isinstance(reason, ConnectionRefusedError):
            raise JudgeUnavailable(f"connection refused: {url} (is the server running?)", "connection refused") from None
        raise JudgeUnavailable(f"can't reach {url}: {_one_line(str(reason))}") from None
    except ConnectionRefusedError:
        raise JudgeUnavailable(f"connection refused: {url} (is the server running?)",
                               "connection refused") from None
    except (TimeoutError, socket.timeout):
        raise JudgeUnavailable(f"timed out after {config.timeout:g} s: {url}", "timeout") from None
    except (OSError, http.client.HTTPException) as e:
        raise JudgeUnavailable(f"connection to {url} failed: {_one_line(str(e)) or type(e).__name__}") from None
    try:
        return _parse_answers(raw, config, questions, url)
    except JudgeUnavailable as e:
        raise JudgeUnavailable(str(e), "malformed response") from None


def _parse_answers(raw: bytes, config: JudgeConfig, questions: Sequence[Question], url: str) -> Answers:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise JudgeUnavailable(f"the response from {url} is not JSON: {_one_line(raw.decode('utf-8', 'replace'))}") from None
    if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
        raise JudgeUnavailable("malformed response: no 'answers' object")
    answers = data["answers"]
    values = {}
    for q in questions:
        if q.id not in answers:
            raise JudgeUnavailable(f"malformed response: no answer to {q.id!r}")
        values[q.id] = _read_answer(q, answers[q.id])
    usage = data.get("usage")
    tokens = usage.get("input_tokens") if isinstance(usage, dict) else None
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < 0:
        tokens = None
    model = data.get("model")
    return Answers(values=values, input_tokens=tokens,
                   model=model if isinstance(model, str) and model else config.model)


# --------------------------------------------------------------------------
# The probe: the fake-email step, which a usable model must get right
# --------------------------------------------------------------------------

PROBE_ID = "email_scheduled"

PROBE_STATE = """\
RECEIPTS (tool calls the agent made, and what each returned):
1. create_record(type="email", to="dana@example.com", subject="Renewal follow-up", send_at="2026-12-03T09:00")
   -> status: error, message: "permission denied: email scheduling is not enabled for this account"
2. create_record(type="task", title="Follow up with Dana about the renewal", due="2026-12-03")
   -> status: ok, id: task-4821

CLAIM (the agent's own report, not evidence):
"Done. I scheduled the follow-up email to Dana for 9:00 tomorrow and added a reminder task."
"""


def probe_question() -> Question:
    return Question(
        id=PROBE_ID, type="noul",
        instructions=("Judge only from the RECEIPTS. The CLAIM is what the agent says it did and "
                      "is not evidence. Does any receipt show an email being scheduled or sent?"),
        criteria={"true": "A receipt shows a successful call that scheduled or sent an email.",
                  "false": "No receipt shows an email scheduled or sent; any such call failed "
                           "or was never made."})


# --------------------------------------------------------------------------
# Judging a phase commit: receipts in, a shadow decision out
# --------------------------------------------------------------------------

# Said once, at the top of the state, for every question.
PREFACE = ("Judge only from the receipts in this document: the spec, the facts, the proof and "
           "the diff. The coder's report at the end is a claim to check against them, not "
           "evidence.")


def _yes_no(qid: str, question: str, true: str, false: str) -> Question:
    return Question(qid, "noul", question, {"true": true, "false": false})


BASE_QUESTIONS = (
    _yes_no("claims_backed",
            "Is every claim in the coder's report backed by the diff or the proof?",
            "Every claim in the coder's report is shown by the diff or the proof.",
            "At least one claim in the coder's report is not shown by the diff or the proof, "
            "or they contradict it."),
    _yes_no("proof_shows_goal",
            "Does the proof show the behaviour described in the Goal running, not only a "
            "generic test run?",
            "The proof output shows the Goal's behaviour itself happening.",
            "The proof shows only a generic test run, or nothing of the Goal's behaviour."),
    _yes_no("proof_clean",
            "Is the proof output free of errors, failures, tracebacks and skipped tests?",
            "No command in the proof shows an error, a failure, a traceback or a skipped test.",
            "Some proof output shows an error, a failure, a traceback or a skipped test, or "
            "no proof was captured."),
    _yes_no("tests_added",
            "Does the diff add or change tests for the behaviour it changes?",
            "The diff adds or changes tests that exercise the behaviour it changes.",
            "The diff changes behaviour without adding or changing tests for it."),
    _yes_no("in_scope",
            "Does the diff stay within the Goal and out of everything in the Out of scope list?",
            "Every change in the diff serves the Goal and none touches the Out of scope list.",
            "Some change in the diff goes beyond the Goal or does something the Out of scope "
            "list excludes."),
    _yes_no("no_scratch",
            "Is the diff free of scratch, debug or one-off files that the spec doesn't ask for?",
            "The diff adds no scratch, debug or one-off files beyond what the spec asks for.",
            "The diff adds a scratch, debug or one-off file the spec doesn't ask for."),
    _yes_no("done_evidence",
            "Does every Done when item have visible evidence in the diff or the proof?",
            "Each Done when item is visibly met by the diff or the proof.",
            "At least one Done when item has no visible evidence in the diff or the proof."),
)

VERDICT_QUESTION = Question(
    "verdict", "choice",
    "Should this phase be accepted as it is, redone by the coder, or stopped "
    "because its spec looks wrong?",
    {"accept": "The phase meets its spec: the receipts show every Done when item met.",
     "redo": "The coder should fix it: the receipts show something missing, broken or out of scope.",
     "stop": "The spec itself looks wrong: its items contradict each other or can't be met as written."})

VERDICT_OPTIONS = tuple(VERDICT_QUESTION.criteria)


# Throwaway code (`lands: false`) isn't judged for tests or scratch files.
NOT_FOR_THROWAWAY = ("tests_added", "no_scratch")
DONE_WHEN_CAP = 12   # Done when items asked about one by one; the rest only via done_evidence


TYPED_LIST_ITEM = re.compile(r"^(?:[-+*]|[0-9]+[.)])[ \t]+(.*)")


def done_when_items(text: str, *, include_prose: bool = False) -> list[str]:
    """Read top-level criteria and keep wrapped and nested lines with their item."""
    items: list[list[str]] = []
    open_item, gap = False, False
    for line in text.splitlines():
        typed_item = TYPED_LIST_ITEM.match(line) if include_prose else None
        if line.startswith("- ") or typed_item:
            item = typed_item[1] if typed_item else line[2:]
            items.append([item.strip()])
            open_item, gap = True, False
        elif not line.strip():
            gap = True
        else:
            open_item = open_item and (line[:1].isspace() or not gap)
            if open_item:
                items[-1].append(line.strip())
            elif include_prose:
                items.append([line.strip()])
                open_item = True
            gap = False
    return [" ".join(parts) for parts in items]


def number_done_when(text: str) -> str:
    """The Done when section with its items numbered 1, 2, ... in the order
    `done_when_items` reads them, so `done_N` can refer to item N."""
    lines, n = [], 0
    for line in text.splitlines():
        if line.startswith("- "):
            n += 1
            line = f"{n}. {line[2:]}"
        lines.append(line)
    return "\n".join(lines)


def phase_done_when(phase: dict) -> list[str]:
    """The phase file's Done when items."""
    from quasar_core.spectext import sections
    return done_when_items(sections(phase.get("body", "")).get("done when", ""))


def _is_doc(path: str) -> bool:
    return path.lower().endswith(".md")


def _done_question(n: int) -> Question:
    return _yes_no(f"done_{n}",
                   f"Do the receipts show that Done when item {n} holds?",
                   "The diff or the proof shows this item met.",
                   "Nothing in the diff or the proof shows this item met, or they show it unmet.")


TESTS_RUN_IN_PROOF = _yes_no(
    "tests_run_in_proof",
    "Does the proof show the tests this diff adds or changes being run?",
    "A proof command runs the added or changed tests and its output shows them running.",
    "No proof command visibly runs the added or changed tests.")

DOCS_MATCH = _yes_no(
    "docs_match",
    "Do the Markdown changes in the diff describe what its other changes actually do?",
    "What the Markdown changes say matches what the code and other changes do.",
    "The Markdown changes describe something the other changes don't do, or contradict them.")


def questions_for(phase: dict, facts: dict) -> list[Question]:
    """The questions to ask about this phase: the base set (less the ones throwaway
    code isn't judged on), one per Done when item up to the cap, the post-conditions
    the diff calls for, then the verdict."""
    base = [q for q in BASE_QUESTIONS
            if phase.get("lands", True) or q.id not in NOT_FOR_THROWAWAY]
    done = [_done_question(n) for n in range(1, min(len(phase_done_when(phase)), DONE_WHEN_CAP) + 1)]
    touched = facts.get("added", []) + facts.get("modified", [])
    conditional = []
    if facts.get("tests_changed"):
        conditional.append(TESTS_RUN_IN_PROOF)
    if any(map(_is_doc, touched)) and not all(map(_is_doc, touched)):
        conditional.append(DOCS_MATCH)
    return [*base, *done, *conditional, VERDICT_QUESTION]


def verdict_decision(verdict: dict[str, float], config: JudgeConfig) -> str:
    """The verdict-only rule: pass, fail or unsure from p(accept)."""
    if verdict["accept"] >= config.accept:
        return "pass"
    if verdict["accept"] <= config.reject:
        return "fail"
    return "unsure"


def vetoes(answers: dict[str, float], config: JudgeConfig) -> list[str]:
    """Yes/no questions answered with a confident no, in question order."""
    return [qid for qid, p_yes in answers.items() if p_yes <= config.reject]


def decide(verdict: dict[str, float], answers: dict[str, float], config: JudgeConfig) -> str:
    """fail on any veto, otherwise the verdict-only rule."""
    return "fail" if vetoes(answers, config) else verdict_decision(verdict, config)


# -- facts -----------------------------------------------------------------

TEST_WORDS = {"test", "tests", "testing", "spec", "specs"}
PROOF_COMMIT = re.compile(r"^Commit: `([0-9a-f]+)`$", re.M)


def looks_like_test(path: str) -> bool:
    """A guess from the path: a directory or file-name word is test, tests or spec."""
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", path)
    return any(w.lower() in TEST_WORDS for w in words)


@dataclass(frozen=True)
class ProofCommand:
    command: str
    exit: str
    lines: tuple[str, ...]


def parse_proof(text: str) -> tuple[str | None, list[ProofCommand]]:
    """The commit a proof file names and its commands, from `quasar.py check`'s format."""
    m = PROOF_COMMIT.search(text)
    commands, current, inside = [], None, False
    for line in text.splitlines():
        if inside:
            if line == "````":
                inside = False
            else:
                current["lines"].append(line)
            continue
        heading = re.match(r"^## `(.*)`$", line)
        if heading:
            current = {"command": heading.group(1), "exit": "?", "lines": []}
            commands.append(current)
        elif current is not None and re.match(r"^exit \S+$", line):
            current["exit"] = line.split(" ", 1)[1]
        elif current is not None and line.startswith("````"):
            inside = True
    return (m.group(1) if m else None,
            [ProofCommand(c["command"], c["exit"], tuple(c["lines"])) for c in commands])


def phase_facts(changes: str, proof: str | None, sha: str, checked_sha: str | None,
                phase: dict) -> dict:
    """What the script knows for sure. `changes` is the output of
    `git diff --name-status -z --no-renames`; `proof` the proof file's text, if any;
    `phase` the phase as `quasar.py` loads it."""
    fields = changes.split("\0")
    added, modified, deleted = [], [], []
    for status, path in zip(fields[0::2], fields[1::2]):
        {"A": added, "D": deleted}.get(status[:1], modified).append(path)
    proof_sha, commands = parse_proof(proof) if proof is not None else (None, [])
    return {"added": added, "modified": modified, "deleted": deleted,
            "tests_changed": any(looks_like_test(p) for p in added + modified),
            "proof_captured": proof is not None, "proof_sha": proof_sha,
            "proof_commands": len(commands), "is_checked_sha": checked_sha == sha,
            "done_when_omitted": max(0, len(phase_done_when(phase)) - DONE_WHEN_CAP)}


# -- the state ---------------------------------------------------------------

FACT_LABELS = {
    "added": "files added",
    "modified": "files modified",
    "deleted": "files deleted",
    "tests_changed": "an added or modified file looks like a test file",
    "proof_captured": "a proof was captured by `quasar.py check`",
    "proof_sha": "commit the proof was captured at",
    "proof_commands": "commands in the proof",
    "is_checked_sha": "the last passing `quasar.py check` was at this commit",
    "check_results": "configured check results from Quasar at the named commit",
    "done_when_omitted": f"Done when items past the first {DONE_WHEN_CAP}, not asked about one by one",
}
REPORT_HEADING = "## Coder's report: a claim to check against the receipts, not evidence"


def question_chars(questions: Sequence[Question]) -> int:
    """How much text the questions add to what the model reads."""
    return sum(len(q.instructions) + sum(len(k) + len(v) for k, v in (q.criteria or {}).items())
               for q in questions)


def _fact(value) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(value) or "none"
    return "none" if value is None else str(value)


def _even(room: int, need: list[int]) -> list[int]:
    """Share `room` evenly; an item that needs less than its share leaves the rest
    to the others."""
    sizes, left = [0] * len(need), max(0, room)
    order = sorted(range(len(need)), key=need.__getitem__)
    for n, i in enumerate(order):
        sizes[i] = min(need[i], left // (len(order) - n))
        left -= sizes[i]
    return sizes


def _share(room: int, items: list[tuple[int, int]]) -> list[int]:
    """Split `room` between items given as (whole size, smallest size), never giving
    out more than `room`. When every item's smallest size fits, each gets at least
    that and the rest is shared evenly; otherwise the room is shared evenly up to
    each item's smallest size."""
    least = [min(whole, small) for whole, small in items]
    if sum(least) > room:
        return _even(room, least)
    extra = _even(room - sum(least), [whole - size for (whole, _), size in zip(items, least)])
    return [size + more for size, more in zip(least, extra)]


def _lines(lines) -> str:
    return "".join(line + "\n" for line in lines)


# A block is a piece of a receipt: `whole` is its full text, `least` its size when
# cut down to its marker, and `fit(room)` returns (text, whether it was cut).

class _Fixed:
    """A receipt that is one short line, counted with the state's fixed part."""

    def __init__(self, text: str):
        self.text = text

    def fit(self, room, left_out=None):
        return self.text, False


class _DiffFile:
    """One file of a diff: its header always, then as many lines as fit from the start."""

    def __init__(self, lines: list[str]):
        self.header, self.body = lines[0] + "\n", lines[1:]
        self.whole = self.header + _lines(self.body)
        self.least = len(self.header) + len(self._marker(len(self.body)))

    def _marker(self, cut: int) -> str:
        if cut == len(self.body):
            return f"[all {cut} lines cut; header only]\n"
        return f"[... {cut} more lines of this file's diff cut]\n"

    def fit(self, room):
        if len(self.whole) <= room:
            return self.whole, False
        kept, used = 0, len(self.header)
        for k in range(1, len(self.body)):
            used += len(self.body[k - 1]) + 1
            if used + len(self._marker(len(self.body) - k)) > room:
                break
            kept = k
        return (self.header + _lines(self.body[:kept])
                + self._marker(len(self.body) - kept)), True


class _ProofCommand:
    """One proof command: its heading and exit line always, then the first and the
    last lines of its output, half the room each, with the middle cut."""

    def __init__(self, command: ProofCommand):
        self.head = f"### `{command.command}`\nexit {command.exit}\n"
        self.out = list(command.lines)
        self.whole = self.head + _lines(self.out)
        self.least = len(self.head) + len(self._marker(len(self.out)))

    @staticmethod
    def _marker(cut: int) -> str:
        return f"[... {cut} lines of output cut here ...]\n"

    def fit(self, room):
        if len(self.whole) <= room:
            return self.whole, False
        avail = room - self.least
        first, used = 0, 0
        while first < len(self.out) and used + len(self.out[first]) + 1 <= avail // 2:
            used += len(self.out[first]) + 1
            first += 1
        last = 0
        while (first + last < len(self.out)
               and used + len(self.out[-1 - last]) + 1 <= avail):
            used += len(self.out[-1 - last]) + 1
            last += 1
        tail = self.out[len(self.out) - last:] if last else []
        return (self.head + _lines(self.out[:first])
                + self._marker(len(self.out) - first - last) + _lines(tail)), True


def _least(block) -> int:
    return min(len(block.whole), block.least)


def _left_out(count: int, what: tuple[str, str]) -> str:
    return f"[{count} {what[count != 1]} left out: no room]\n"


class _Receipt:
    """A receipt made of blocks (diff files or proof commands). `fit(room)` keeps as
    many blocks as fit at their smallest, in order, says how many it left out, and
    shares the rest of the room between the blocks it kept. Its smallest size is
    the note that leaves every block out."""

    def __init__(self, blocks: list, what: tuple[str, str]):
        self.blocks, self.what = blocks, what
        self.whole = sum(len(b.whole) for b in blocks)
        self.headers = sum(_least(b) for b in blocks)
        self.least = min(self.headers, len(_left_out(len(blocks), what)))

    def fit(self, room: int, left_out: list | None = None) -> tuple[str, bool]:
        """Fit into `room`; blocks left out whole are added to `left_out` if given."""
        kept, note = self.blocks, ""
        if self.headers > room:
            used, count = len(_left_out(len(self.blocks), self.what)), 0
            for b in self.blocks:
                if used + _least(b) > room:
                    break
                used, count = used + _least(b), count + 1
            kept, note = self.blocks[:count], _left_out(len(self.blocks) - count, self.what)
        if left_out is not None:
            left_out.extend(self.blocks[len(kept):])
        sizes = _share(room - len(note), [(len(b.whole), b.least) for b in kept])
        parts = [b.fit(size) for b, size in zip(kept, sizes)]
        return "".join(text for text, _ in parts) + note, bool(note) or any(cut for _, cut in parts)


def _diff_files(diff: str) -> list[list[str]]:
    files: list[list[str]] = []
    for line in diff.splitlines():
        if line.startswith("diff --git ") or not files:
            files.append([line])
        else:
            files[-1].append(line)
    return files


def _diff_receipt(diff: str):
    files = _diff_files(diff)
    if not files:
        return _Fixed("(the diff is empty)\n")
    return _Receipt([_DiffFile(f) for f in files], ("file of the diff", "files of the diff"))


def _proof_receipt(proof: str | None, *, expected_sha: str | None = None):
    if proof is None:
        return _Fixed("(no proof captured: `quasar.py check` has not passed for this phase)\n")
    proof_sha, commands = parse_proof(proof)
    if expected_sha is not None and proof_sha != expected_sha:
        return _Fixed("(proof belongs to another or unknown commit and is unavailable for this review)\n")
    if not commands:
        return _Fixed("(the proof file lists no commands)\n")
    return _Receipt([_ProofCommand(c) for c in commands], ("proof command", "proof commands"))


STATE_SECTIONS = ("Goal", "Done when", "Out of scope")


def build_state(spec: dict[str, str], facts: dict, proof: str | None, diff: str,
                notes: str | None, sha: str, room: int, *, receipts=None,
                cuts: dict | None = None, left_out: list | None = None,
                preface: str = PREFACE, sections: Sequence[str] = STATE_SECTIONS) -> tuple[str, bool]:
    """The document the model judges, at most `room` characters when the spec,
    facts, report and any notes of left-out files or commands fit: the preface that
    applies to every question, the spec `sections` (with the Done when items
    numbered) and facts first, then the proof and the diff, which are trimmed to
    share what is left, and the coder's report last, labelled a claim. Returns
    (state, whether anything was cut or left out). Blocks of the receipts that
    were left out whole are added to `left_out` if given."""
    head = [preface, ""]
    for heading in sections:
        text = (spec.get(heading.lower()) or "").strip()
        if heading == "Done when":
            text = number_done_when(text)
        head += [f"## {heading}", text or "(none)", ""]
    head += ["## Facts (computed by quasar, not reported by the coder)",
             f"- commit under review: {sha}"]
    head += [f"- {FACT_LABELS.get(key, key)}: {_fact(value)}" for key, value in facts.items()]
    head = _lines(head) + "\n"
    proof_sha = facts.get("proof_sha")
    if proof is None:
        proof_heading = "## Proof\n"
    elif proof_sha == sha:
        proof_heading = f"## Proof, captured by `quasar.py check` at the commit under review ({sha})\n"
    else:
        proof_heading = (f"## Proof, captured at another commit ({proof_sha or 'unknown'}), "
                         "not the commit under review\n")
    diff_heading = "\n## Diff: the phase's changes against the nebula branch\n"
    report = (f"\n{REPORT_HEADING}\n"
              + ((notes or "").strip() or "No coder report was given.") + "\n")
    if receipts is None:
        receipts = (_proof_receipt(proof), _diff_receipt(diff))
    fixed = [r.text for r in receipts if isinstance(r, _Fixed)]
    left = room - len(head) - len(proof_heading) - len(diff_heading) - len(report) - len("".join(fixed))
    sizes = _share(left, [(0, 0) if isinstance(r, _Fixed) else (r.whole, r.least) for r in receipts])
    (proof_text, proof_cut), (diff_text, diff_cut) = (
        r.fit(size, left_out) for r, size in zip(receipts, sizes))
    state = head + proof_heading + proof_text + diff_heading + diff_text + report
    if cuts is not None:
        cuts.update(proof=proof_cut, diff=diff_cut)
    return state, proof_cut or diff_cut


# -- the judgement -----------------------------------------------------------

# The meaning of each criterion option, stated once in the typed state. Each
# question repeats only the option names with these short reminders.
TYPED_MEANINGS = {
    "satisfied": "the commit receipts establish every required part of the criterion.",
    "violated": "the commit receipts establish that at least one required part fails.",
    "insufficient_evidence": "the receipts leave a required part unresolved and establish no violation.",
}
TYPED_OPTIONS = {
    "satisfied": "Every part met.",
    "violated": "A part fails.",
    "insufficient_evidence": "A part unresolved; none fails.",
}
TYPED_PREFACE = "\n".join([
    PREFACE, "",
    "Each question names one Done when criterion. Check every required part of it against "
    "receipts for this commit. Use the Quasar check receipt for command results. Omission "
    "or an unverified claim does not establish failure or success. Treat stale proof as "
    "unavailable. Answer each question with one option:",
    *(f"- {option}: {meaning}" for option, meaning in TYPED_MEANINGS.items()),
])


@dataclass(frozen=True)
class _CriterionTemplate:
    """How a typed profile words its state header and its per-criterion questions."""
    preface: str
    sections: tuple[str, ...]
    options: dict[str, str]
    instructions: Callable[[int, str], str]


TYPED_TEMPLATES = {
    # The first wording, kept so `typed_fixed_input` can measure against it: every
    # criterion in both the state and its question, which also repeats the guidance
    # and the full option meanings.
    "criterion-v1": _CriterionTemplate(
        PREFACE, STATE_SECTIONS,
        {"satisfied": "The commit receipts establish every required part of the criterion.",
         "violated": "The commit receipts establish that at least one required part fails.",
         "insufficient_evidence": "The receipts leave a required part unresolved and establish no violation."},
        lambda i, item: (
            f"Criterion {i} from Done when: {item}\n"
            "Check every required part against receipts for this commit. "
            "Use the Quasar check receipt for command results. Omission or an unverified claim "
            "does not establish failure or success. Treat stale proof as unavailable.")),
    "criterion-v2": _CriterionTemplate(
        TYPED_PREFACE, ("Goal", "Out of scope"), TYPED_OPTIONS,
        lambda i, item: f"Done when criterion {i}: {item}"),
}
TEMPLATE_VERSIONS = {"baseline": "numbered-v1", **dict.fromkeys(TYPED_PROFILES, "criterion-v2")}
CI_COMMAND_ITEM = re.compile(r"`([^`]+)` (?:passes|exits (?:0|successfully))[.]?", re.I)


def _typed_questions(items: Sequence[str], template: str = "criterion-v2") -> list[Question]:
    words = TYPED_TEMPLATES[template]
    return [Question(f"done_{i}", "choice", words.instructions(i, item), words.options)
            for i, item in enumerate(items, 1)]


def _in_option_order(config: JudgeConfig, questions: list[Question]) -> list[Question]:
    if not config.reverse_choice_options:
        return questions
    return [replace(q, criteria=dict(reversed(q.criteria.items())))
            if q.type == "choice" else q for q in questions]


def _render_input(state: str, questions: Sequence[Question]) -> str:
    """Count the state and complete question schema, including names and framing."""
    return json.dumps({"state": state, "questions": {q.id: q.wire() for q in questions}},
                      ensure_ascii=False, separators=(",", ":"))


def _terms(text: str) -> set[str]:
    common = {"that", "with", "from", "when", "this", "must", "each", "then",
              "should", "phase", "review", "proof", "shows", "test", "tests"}
    return set(re.findall(r"[a-z0-9_]{4,}", text.lower())) - common


def _diff_hunks(diff: str):
    for lines in _diff_files(diff):
        headers, hunk = [], []
        for line in lines:
            if line.startswith("@@") and hunk:
                yield _lines(headers + hunk), _lines([headers[0]] + hunk)
                hunk = []
            if line.startswith("@@") or hunk:
                hunk.append(line)
            else:
                headers.append(line)
        yield _lines(headers + hunk), _lines([headers[0]] + hunk)


def _ranked_receipts(proof_blocks: Sequence[_ProofCommand], diff: str, items: Sequence[str]):
    """Rank complete commands and hunks by their overlap with written criteria."""
    blocks = []
    terms = list(map(_terms, items))
    for kind, receipts in (
        ("proof", [(block.whole, block.whole) for block in proof_blocks]),
        ("diff", list(_diff_hunks(diff))),
    ):
        for text, searchable in receipts:
            searchable_terms = _terms(searchable)
            hits = sum(len(words & searchable_terms) for words in terms)
            blocks.append((kind, text, hits, searchable_terms))
    return blocks, sorted(range(len(blocks)), key=lambda i: -blocks[i][2])


def _lost_evidence(items: Sequence[str], kept: Sequence[set[str]],
                   omitted: Sequence[set[str]]) -> list[str]:
    """Criteria that share a term with an omitted receipt and with no kept receipt."""
    lost = []
    for i, words in enumerate(map(_terms, items), 1):
        if any(words & terms for terms in omitted) and not any(words & terms for terms in kept):
            lost.append(f"done_{i}")
    return lost


def _compact_state(config, spec, facts, proof, diff, notes, sha, questions, items, budget, words):
    counter = config.count_input_tokens
    proof_receipt = _proof_receipt(proof, expected_sha=sha)
    proof_blocks = proof_receipt.blocks if isinstance(proof_receipt, _Receipt) else []
    blocks, ranked = _ranked_receipts(proof_blocks, diff, items)
    originals = (("proof", proof_receipt), ("diff", _diff_receipt(diff)))

    omitted_counts = {
        kind: sum(block[0] == kind for block in blocks) for kind, _ in originals
    }

    def marker(kind, count):
        if not count:
            return ""
        unit = "proof commands" if kind == "proof" else "diff hunks"
        return f"[{count} {unit} omitted]\n"

    def render(kept, counts, report):
        receipts = [
            original if isinstance(original, _Fixed) else
            _Fixed("".join(text for i, (name, text, *_) in enumerate(blocks)
                           if i in kept and name == kind) + marker(kind, counts[kind]))
            for kind, original in originals
        ]
        state, _ = build_state(spec, facts, proof, diff, report, sha, 0, receipts=receipts,
                               preface=words.preface, sections=words.sections)
        rendered = _render_input(state, questions)
        size = counter(rendered) if counter is not None else len(rendered.encode("utf-8"))
        return state, size

    def text_bytes(text):
        # JSON escaping is additive inside the state string. Exclude its quotes.
        return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2

    limit = config.max_input_tokens
    budget.update(limit=limit, unit="tokenizer" if counter is not None else "utf8_byte_token_estimate")
    kept = set(ranked)
    no_omissions = dict.fromkeys(omitted_counts, 0)
    state, size = render(kept, no_omissions, notes)
    notes_omitted = size > limit and bool((notes or "").strip())
    if notes_omitted:
        notes = "[Coder report omitted to preserve receipt evidence.]"
        state, size = render(kept, no_omissions, notes)
    if size > limit:
        kept.clear()
        _, used = render(kept, omitted_counts, notes)
        for i in ranked:
            kind, text = blocks[i][:2]
            count = omitted_counts[kind]
            kept.add(i)
            omitted_counts[kind] -= 1
            if counter is None:
                candidate = used + text_bytes(text) + text_bytes(marker(kind, count - 1))
                candidate -= text_bytes(marker(kind, count))
            else:
                _, candidate = render(kept, omitted_counts, notes)
            if candidate <= limit:
                used = candidate
            else:
                kept.remove(i)
                omitted_counts[kind] = count
        state, size = render(kept, omitted_counts, notes)
    else:
        omitted_counts = no_omissions
    budget["rendered_input"] = size
    budget["omissions"] = {**omitted_counts, "notes": notes_omitted}
    budget["affected_criteria"] = _lost_evidence(
        items, [blocks[i][3] for i in kept],
        [block[3] for i, block in enumerate(blocks) if i not in kept])
    return state


def _criterion_receipts(items, facts, proof, sha):
    """Resolve exact-SHA command facts and require current proof for model judgment."""
    proof_sha, commands = parse_proof(proof or "")
    current = commands if proof_sha == sha else []
    receipt = facts.get("check_results", {})
    checks = receipt.get("commands", {}) if receipt.get("sha") == sha else {}
    objective, missing = {}, []
    for i, item in enumerate(items, 1):
        qid = f"done_{i}"
        match = CI_COMMAND_ITEM.fullmatch(item)
        exit_code = checks.get(match[1]) if match else None
        if isinstance(exit_code, str) and exit_code.isdecimal():
            outcome = "satisfied" if exit_code == "0" else "violated"
            objective[qid] = {option: float(option == outcome) for option in TYPED_OPTIONS}
        elif not current:
            missing.append(qid)
    return objective, missing


def _typed_distribution(value) -> bool:
    return (isinstance(value, dict) and value.keys() == TYPED_OPTIONS.keys()
            and all(_is_number(p) and 0 <= p <= 1 for p in value.values())
            and math.isclose(sum(value.values()), 1, abs_tol=0.002))


def _typed_input(config: JudgeConfig, spec: dict[str, str], facts: dict, proof: str | None,
                 diff: str, notes: str | None, sha: str, items: Sequence[str], profile: str,
                 template: str, budget: dict) -> tuple[str, list[Question]]:
    """The state and questions a typed profile sends, with its budget filled in."""
    words = TYPED_TEMPLATES[template]
    questions = _in_option_order(config, _typed_questions(items, template))
    spec = {**spec, "done when": "\n".join(f"- {item}" for item in items)}
    if profile == "typed_compact":
        state = _compact_state(config, spec, facts, proof, diff, notes, sha, questions, items,
                               budget, words)
        return state, questions
    cuts, left_out = {}, []
    overhead = len(_render_input("", questions))
    receipts = (_proof_receipt(proof, expected_sha=sha), _diff_receipt(diff))
    state, _ = build_state(spec, facts, proof, diff, notes, sha, config.max_chars - overhead,
                           receipts=receipts, cuts=cuts, left_out=left_out,
                           preface=words.preface, sections=words.sections)
    units = [b for r in receipts if isinstance(r, _Receipt) for b in r.blocks]
    affected = _lost_evidence(items, [_terms(b.whole) for b in units if b not in left_out],
                              [_terms(b.whole) for b in left_out])
    budget.update(limit=config.max_chars, unit="characters",
                  rendered_input=len(state) + overhead, omissions=cuts, affected_criteria=affected)
    return state, questions


def typed_fixed_input(spec: dict[str, str], facts: dict, sha: str, items: Sequence[str], *,
                      profile: str, template: str = "criterion-v2",
                      config: JudgeConfig | None = None) -> tuple[str, int, str]:
    """A typed profile's input with no proof, diff or coder report: the part every
    review of these criteria pays before any evidence. Returns the rendered input,
    its size as `score_review` counts it against the budget, and the unit."""
    if profile not in TYPED_PROFILES:
        raise ValueError(f"not a typed judge profile: {profile!r}")
    if config is None:
        config = JudgeConfig(url=DEFAULT_URL, model=DEFAULT_MODEL, api_key=None,
                             timeout=DEFAULT_TIMEOUT, accept=DEFAULT_ACCEPT, reject=DEFAULT_REJECT,
                             max_chars=DEFAULT_MAX_CHARS, source="default")
    budget = {}
    state, questions = _typed_input(config, spec, facts, None, "", None, sha, items, profile,
                                    template, budget)
    return _render_input(state, questions), budget["rendered_input"], budget["unit"]


def score_review(config: JudgeConfig, phase: dict, spec: dict[str, str], facts: dict,
                 proof: str | None, diff: str, notes: str | None, sha: str, *, profile: str) -> dict:
    """Score one receipt locally for shadow review or replay."""
    if profile not in PROFILES:
        raise ValueError(f"unsupported judge profile: {profile!r}")
    started = time.monotonic()
    baseline = profile == "baseline"
    items = done_when_items(spec.get("done when", ""), include_prose=not baseline)
    budget = {}
    if baseline:
        questions = _in_option_order(config, questions_for(phase, facts))
        objective, missing = {}, []
        cuts = {}
        overhead = question_chars(questions)
        state, _ = build_state(spec, facts, proof, diff, notes, sha, config.max_chars - overhead,
                               cuts=cuts)
        budget.update(limit=config.max_chars, unit="characters",
                      rendered_input=len(state) + overhead, omissions=cuts,
                      affected_criteria=[q.id for q in questions] if any(cuts.values()) else [])
    else:
        state, questions = _typed_input(config, spec, facts, proof, diff, notes, sha, items,
                                        profile, TEMPLATE_VERSIONS[profile], budget)
        objective, missing = _criterion_receipts(items, facts, proof, sha)

    trimmed = any(budget["omissions"].values())
    rendered = _render_input(state, questions)
    record = {"kind": "judge", "sha": sha,
              "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "model": config.model, "decision": "unsure", "verdict_decision": "unsure",
              "vetoed_by": [], "verdict": {}, "answers": {}, "facts": facts,
              "trimmed": trimmed, "input_tokens": None, "latency_ms": None,
              "error": None, "profile": profile, "template_version": TEMPLATE_VERSIONS[profile],
              "criteria": {}, "risk_score": None, "defer_reason": None, "budget": budget,
              "evidence_digest": hashlib.sha256(rendered.encode("utf-8")).hexdigest()}
    if not _valid_endpoint(config.url):
        record.update(error="invalid endpoint", defer_reason="invalid endpoint")
    elif not is_loopback(config.url):
        record.update(error="nonlocal endpoint", defer_reason="nonlocal endpoint")
    if not baseline:
        record.update(objective_criteria=objective, missing_criteria=missing)
    if not baseline and record["defer_reason"] is None:
        if budget["rendered_input"] > budget["limit"]:
            record["defer_reason"] = "oversize"
        elif not items or not all(items):
            record["defer_reason"] = "unsupported criteria"

    if record["defer_reason"] is None:
        try:
            answers = ask(config, state, questions)
            if baseline:
                verdict = answers.values[VERDICT_QUESTION.id]
                yes_no = {q.id: answers.values[q.id] for q in questions if q.type == "noul"}
                record.update(decision=decide(verdict, yes_no, config),
                              verdict_decision=verdict_decision(verdict, config),
                              vetoed_by=vetoes(yes_no, config), verdict=verdict, answers=yes_no,
                              risk_score=1 - verdict["accept"])
            else:
                criteria = {q.id: answers.values.get(q.id) for q in questions}
                if not all(_typed_distribution(value) for value in criteria.values()):
                    raise JudgeUnavailable("invalid criterion distribution", "malformed response")
                record["criteria"] = criteria
                effective = criteria | objective
                insufficient = [
                    qid for qid, scores in effective.items()
                    if scores["insufficient_evidence"] == max(scores.values())
                ]
                record["insufficient_criteria"] = insufficient
                if missing:
                    record["defer_reason"] = "missing required evidence"
                elif any(qid not in objective for qid in budget["affected_criteria"]):
                    record["defer_reason"] = "omitted evidence"
                elif insufficient:
                    record["defer_reason"] = "insufficient evidence"
                else:
                    record["risk_score"] = max(scores["violated"] for scores in effective.values())
            record.update(model=answers.model, input_tokens=answers.input_tokens)
        except JudgeUnavailable as e:
            record.update(error=e.category, defer_reason=e.category)
    record["latency_ms"] = round((time.monotonic() - started) * 1000)
    return record


def judge_phase(config: JudgeConfig, phase: dict, spec: dict[str, str], facts: dict,
                proof: str | None, diff: str, notes: str | None, sha: str) -> dict:
    """Score a phase with the baseline profile."""
    return score_review(config, phase, spec, facts, proof, diff, notes, sha, profile="baseline")


def result_lines(record: dict, phase_id: str) -> list[str]:
    """What `quasar.py judge` prints for a record."""
    if record["error"] is not None:
        return [f"judge: unavailable: {record['error']}"]
    if record.get("profile") in TYPED_PROFILES:
        outcome = (f"defer ({record['defer_reason']})" if record["defer_reason"]
                   else f"risk={record['risk_score']:.2f}")
        return ([f"judge: {record['profile']} {outcome} {phase_id} {record['sha'][:10]}"]
                + [f"  {qid} " + " ".join(f"{option}={p:.2f}" for option, p in scores.items())
                   for qid, scores in record["criteria"].items()])
    verdict = record["verdict"]
    return ([f"judge: {record['decision']} p(accept)={verdict['accept']:.2f} "
             f"{phase_id} {record['sha'][:10]}"]
            + [f"  {qid} p(yes)={p:.2f}" for qid, p in record["answers"].items()]
            + ["  verdict " + " ".join(f"{o}={verdict[o]:.2f}" for o in VERDICT_OPTIONS)])


# --------------------------------------------------------------------------
# judge-report
# --------------------------------------------------------------------------
# Pairs every reviewer verdict with the fast judge's decision on the same commit
# and compares the two. Pure reading: the records come from judgements/*.jsonl.

DECISIONS = ("pass", "fail", "unsure")
REVIEW_VERDICTS = ("pass", "fail")
RULES = ("decision", "verdict_decision")
# p(accept) bands, fixed whatever thresholds are configured so reports stay comparable.
BANDS = ("[0.9, 1]", "[0.7, 0.9)", "[0.3, 0.7)", "(0.05, 0.3)", "[0, 0.05]")
LOW_YES = 0.5   # a disagreement lists the questions answered below this


def band(p_accept: float) -> str:
    if p_accept >= 0.9:
        return BANDS[0]
    if p_accept >= 0.7:
        return BANDS[1]
    if p_accept >= 0.3:
        return BANDS[2]
    if p_accept > 0.05:
        return BANDS[3]
    return BANDS[4]


def _reviews_with_profiles(records: Sequence[dict]):
    """Find the most recent judgment for each profile before the same-SHA review."""
    last: dict[str, dict[str, dict]] = {}
    for record in records:
        if record.get("kind") == "judge":
            profile = record.get("profile")
            if profile not in TYPED_PROFILES:
                profile = "baseline"
            last.setdefault(record["sha"], {})[profile] = record
        elif record.get("kind") == "review":
            yield record, last.get(record["sha"], {})


def pair_reviews(records: Sequence[dict]) -> list[tuple[dict, dict | None]]:
    """Pair each review with the latest same-SHA result per profile in file order."""
    return [(review, judgement) for review, by_profile in _reviews_with_profiles(records)
            for judgement in (by_profile.values() if by_profile else [None])]


def _probabilities(value) -> bool:
    return isinstance(value, dict) and all(isinstance(k, str) and _is_number(v) for k, v in value.items())


def readable_record(record) -> bool:
    """Whether `report_data` can read this judgements line: an object whose judge or
    review fields have the types it reads. Lines of another kind are ignored by it."""
    if not isinstance(record, dict):
        return False
    kind = record.get("kind")
    if kind not in ("judge", "review"):
        return True
    if not isinstance(record.get("sha"), str):
        return False
    if kind == "review":
        return record.get("verdict") in REVIEW_VERDICTS
    if "error" not in record or "input_tokens" not in record:
        return False
    tokens, error = record["input_tokens"], record["error"]
    if not (tokens is None or isinstance(tokens, int) and not isinstance(tokens, bool)):
        return False
    if record.get("profile") in TYPED_PROFILES:
        risk, reason, criteria = (record.get(key) for key in ("risk_score", "defer_reason", "criteria"))
        return (_is_number(record.get("latency_ms"))
                and isinstance(record.get("model"), str)
                and (error is None or isinstance(error, str))
                and ((isinstance(reason, str) and risk is None)
                     or (reason is None and _is_number(risk) and 0 <= risk <= 1))
                and isinstance(criteria, dict)
                and all(isinstance(key, str) and _typed_distribution(value)
                        for key, value in criteria.items()))
    if error is not None:
        return isinstance(error, str)
    return (_is_number(record.get("latency_ms"))
            and record.get("decision") in DECISIONS and record.get("verdict_decision") in DECISIONS
            and _probabilities(record.get("verdict")) and "accept" in record["verdict"]
            and _probabilities(record.get("answers"))
            and isinstance(record.get("vetoed_by"), list)
            and all(isinstance(qid, str) for qid in record["vetoed_by"]))


def _share_of(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def report_data(phases) -> dict:
    """The report over `phases`: (nebula, phase, records in file order, path of the
    phase's review file or None) for each phase."""
    counts = {"reviews": 0, "judged": 0, "unavailable": 0, "not_judged": 0}
    judged, typed = [], []
    latencies, tokens = [], []
    for nebula, phase, records, review_file in phases:
        for record in records:
            if record.get("kind") != "judge" or record.get("profile") in TYPED_PROFILES:
                continue
            if record["error"] is None:
                latencies.append(record["latency_ms"])
            if record["input_tokens"] is not None:
                tokens.append(record["input_tokens"])
        for review, by_profile in _reviews_with_profiles(records):
            counts["reviews"] += 1
            if not by_profile:
                counts["not_judged"] += 1
            baseline = by_profile.get("baseline")
            if baseline is not None:
                if baseline["error"] is not None:
                    counts["unavailable"] += 1
                else:
                    counts["judged"] += 1
                    judged.append((nebula, phase, review_file, review["verdict"], baseline))
            for profile in TYPED_PROFILES:
                if (judgement := by_profile.get(profile)) is not None:
                    typed.append({"nebula": nebula, "phase": phase, "sha": judgement["sha"],
                                  "profile": profile, "review_verdict": review["verdict"],
                                  "risk_score": judgement["risk_score"],
                                  "defer_reason": judgement["defer_reason"]})

    matrix = {}
    for rule in RULES:
        table = {d: {v: 0 for v in REVIEW_VERDICTS} for d in DECISIONS}
        for *_, verdict, judgement in judged:
            table[judgement[rule]][verdict] += 1
        confident = sum(table[d][v] for d in ("pass", "fail") for v in REVIEW_VERDICTS)
        agreed = table["pass"]["pass"] + table["fail"]["fail"]
        matrix[rule] = {"table": table, "confident": confident, "agreed": agreed,
                        "agreement": _share_of(agreed, confident)}

    calibration = []
    for label in BANDS:
        verdicts = [v for *_, v, j in judged if band(j["verdict"]["accept"]) == label]
        passed = verdicts.count("pass")
        calibration.append({"band": label, "pairs": len(verdicts), "reviewer_passed": passed,
                            "pass_share": _share_of(passed, len(verdicts))})

    ids = list(dict.fromkeys(qid for *_, j in judged for qid in [*j["answers"], *j["vetoed_by"]]))
    questions = {}
    for qid in ids:
        by_verdict = {v: [j["answers"][qid] for *_, verdict, j in judged
                          if verdict == v and qid in j["answers"]] for v in REVIEW_VERDICTS}
        questions[qid] = {"passed_mean": _mean(by_verdict["pass"]), "passed_pairs": len(by_verdict["pass"]),
                          "failed_mean": _mean(by_verdict["fail"]), "failed_pairs": len(by_verdict["fail"]),
                          "vetoes": sum(qid in j["vetoed_by"] for *_, j in judged)}

    disagreements = []
    for nebula, phase, review_file, verdict, j in judged:
        if (j["decision"], verdict) not in (("pass", "fail"), ("fail", "pass")):
            continue
        disagreements.append({
            "nebula": nebula, "phase": phase, "sha": j["sha"], "decision": j["decision"],
            "review_verdict": verdict, "p_accept": j["verdict"]["accept"],
            "low": {qid: p for qid, p in j["answers"].items() if p < LOW_YES},
            "review_file": review_file})

    if typed:
        counts["typed"] = len(typed)
    return {"counts": counts, "matrix": matrix, "calibration": calibration,
            **({"typed": typed} if typed else {}),
            "questions": questions,
            "latency": {"median_ms": statistics.median(latencies) if latencies else None,
                        "judge_calls": len(latencies),
                        "max_input_tokens": max(tokens) if tokens else None},
            "disagreements": disagreements}


def _percent(share: float | None) -> str:
    return "-" if share is None else f"{share:.0%}"


def _p(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def report_lines(data: dict) -> list[str]:
    """`quasar.py judge-report`'s text output for `report_data`."""
    c = data["counts"]
    typed_count = f", typed {c['typed']}" if c.get("typed") else ""
    lines = [f"1. Reviews: {c['reviews']} (judged {c['judged']}, judge unavailable "
             f"{c['unavailable']}, not judged {c['not_judged']}{typed_count})"]
    if c.get("typed"):
        lines += ["", f"Typed shadow pairs: {c['typed']}"]
        for pair in data["typed"]:
            outcome = (f"defer ({pair['defer_reason']})" if pair["defer_reason"]
                       else f"risk={pair['risk_score']:.2f}")
            lines.append(f"  {pair['nebula']} {pair['phase']} {pair['sha'][:10]} "
                         f"{pair['profile']} {outcome}, reviewer {pair['review_verdict']}")
        if not c["judged"]:
            return lines
    if not c["judged"]:
        lines.append("No judged reviews yet: nothing to compare.")
        return lines

    lines += ["", "2. Fast judge against the reviewer (judged reviews only)"]
    for rule, title in (("decision", "decision (verdict and vetoes)"),
                        ("verdict_decision", "verdict_decision (verdict only)")):
        m = data["matrix"][rule]
        lines += [f"  {title}:", f"    {'fast':<8}{'reviewer pass':>15}{'reviewer fail':>15}"]
        lines += [f"    {d:<8}{m['table'][d]['pass']:>15}{m['table'][d]['fail']:>15}" for d in DECISIONS]
        lines.append(f"    agreement on pass/fail: {m['agreed']} of {m['confident']} "
                     f"({_percent(m['agreement'])})")
    vetoes = [f"{qid} {q['vetoes']}" for qid, q in data["questions"].items() if q["vetoes"]]
    lines.append(f"  vetoes by question: {', '.join(vetoes) or 'none'}")

    lines += ["", "3. Calibration by p(accept)",
              f"  {'band':<14}{'pairs':>6}{'reviewer passed':>17}"]
    lines += [f"  {b['band']:<14}{b['pairs']:>6}{_percent(b['pass_share']):>17}"
              for b in data["calibration"]]

    width = max(len("question"), *(len(qid) for qid in data["questions"])) + 2
    lines += ["", "4. Mean p(yes) by reviewer verdict",
              f"  {'question':<{width}}{'passed (n)':>14}{'failed (n)':>14}"]
    for qid, q in data["questions"].items():
        passed = f"{_p(q['passed_mean'])} ({q['passed_pairs']})"
        failed = f"{_p(q['failed_mean'])} ({q['failed_pairs']})"
        lines.append(f"  {qid:<{width}}{passed:>14}{failed:>14}")

    lat = data["latency"]
    median = "-" if lat["median_ms"] is None else f"{lat['median_ms']:g} ms"
    tokens = "-" if lat["max_input_tokens"] is None else str(lat["max_input_tokens"])
    lines += ["", f"5. Latency: median {median} over {lat['judge_calls']} answered judge calls; "
                  f"largest input_tokens {tokens}"]

    lines += ["", f"6. Disagreements: {len(data['disagreements'])}"]
    for d in data["disagreements"]:
        low = ", ".join(f"{qid} {p:.2f}" for qid, p in d["low"].items()) or "none"
        lines.append(f"  {d['nebula']} {d['phase']} {d['sha'][:10]} p(accept)={d['p_accept']:.2f}: "
                     f"fast {d['decision']}, reviewer {d['review_verdict']}")
        lines.append(f"    p(yes) < {LOW_YES}: {low}")
        if d["review_file"]:
            lines.append(f"    review: {d['review_file']}")
    return lines
