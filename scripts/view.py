"""Local review page for a nebula: Markdown to HTML, the comment store and a
small web server bound to this machine. Used by `quasar.py view` and
`quasar.py comments`. Only the Python standard library is used.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import socketserver
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IDLE_SECONDS = 30 * 60     # the server stops this long after the last request
WAIT_SECONDS = 2 * 60 * 60  # `view --wait` gives up after this long with nothing sent
MAX_BODY = 10_000          # characters in one comment or reply


class LoopbackServer(ThreadingHTTPServer):
    """A ThreadingHTTPServer that skips the reverse DNS lookup HTTPServer makes
    for its server_name. Nothing here uses the name, and where DNS is slow or
    unreachable (GitHub's macOS runners, a laptop offline or on a VPN) the lookup
    stalls for 35 seconds or more before the server starts."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = str(host), port
MAX_QUOTE = 4_000
MAX_SEEN = 20_000_000      # bytes in a POST of what the person has seen: every section's text
PAGE = Path(__file__).with_name("view.html")


class ViewError(Exception):
    pass


class Conflict(ViewError):
    """The request was made against a page that is no longer current."""


# --------------------------------------------------------------------------
# Markdown to HTML (the subset nebulas use; raw HTML is always escaped)
# --------------------------------------------------------------------------

FENCE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})\s*([^`\s]*)")
HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
RULE = re.compile(r"^ {0,3}([-*_])( *\1){2,} *$")
ITEM = re.compile(r"^( {0,3})([-*+]|\d{1,9}[.)])( +|$)(.*)$")
QUOTE = re.compile(r"^ {0,3}> ?")
TABLE_RULE = re.compile(r"^ {0,3}\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
SAFE_LINK = re.compile(r"^(https?://|mailto:|#)", re.I)


def inline(text: str) -> str:
    kept: list[str] = []

    def keep(markup: str) -> str:
        kept.append(markup)
        return f"\x00{len(kept) - 1}\x00"

    def link(m: re.Match) -> str:
        label, url = m.group(1), html.unescape(m.group(2))
        if not SAFE_LINK.match(url):
            return m.group(0)
        return keep(f'<a href="{html.escape(url)}" target="_blank" rel="noopener">') + label + keep("</a>")

    text = re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)",
                  lambda m: keep(f"<code>{html.escape(m.group(2).strip(), quote=False)}</code>"), text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)\)", link, text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)", r"<em>\1</em>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], text)


def _is_table(lines: list[str], i: int) -> bool:
    return ("|" in lines[i] and i + 1 < len(lines) and "|" in lines[i + 1]
            and bool(TABLE_RULE.match(lines[i + 1])))


def _starts_block(lines: list[str], i: int) -> bool:
    """True if this line ends the paragraph before it."""
    line = lines[i]
    if FENCE.match(line) or HEADING.match(line) or RULE.match(line) or QUOTE.match(line):
        return True
    m = ITEM.match(line)
    if m and m.group(4):
        return not m.group(2)[0].isdigit() or m.group(2)[:-1] == "1"
    return _is_table(lines, i)


def _cells(row: str) -> list[str]:
    row = row.strip()
    row = row[1:] if row.startswith("|") else row
    row = row[:-1] if row.endswith("|") and not row.endswith("\\|") else row
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]


def _row(text: str, tag: str, width: int) -> str:
    cells = (_cells(text) + [""] * width)[:width]
    return "<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cells) + "</tr>"


def _list(lines: list[str], i: int) -> tuple[str, int]:
    first = ITEM.match(lines[i])
    ordered = first.group(2)[0].isdigit()
    items: list[list[str]] = []
    while i < len(lines):
        m = ITEM.match(lines[i])
        if not m or m.group(2)[0].isdigit() != ordered or RULE.match(lines[i]):
            break
        offset = len(m.group(1)) + len(m.group(2)) + (min(len(m.group(3)), 4) if m.group(4) else 1)
        near = min(offset, len(m.group(1)) + 2)   # lenient: two spaces already nest
        body, blank = [m.group(4)], False
        i += 1
        while i < len(lines):
            line = lines[i]
            if not line.strip():
                body.append("")
                blank = True
            else:
                indent = len(line) - len(line.lstrip())
                if indent >= near:
                    body.append(line[min(indent, offset):])
                    blank = False
                elif blank or ITEM.match(line) or _starts_block(lines, i):
                    break
                else:
                    body.append(line.strip())   # a wrapped line without its indent
            i += 1
        while body and not body[-1]:
            body.pop()
        items.append(body)
    loose = any("" in body for body in items)
    out = []
    for body in items:
        inner = _blocks(body)
        if not loose:
            inner = re.sub(r"^<p>(.*?)</p>", r"\1", inner, count=1, flags=re.S)
        out.append(f"<li>{inner}</li>")
    start = first.group(2)[:-1]
    tag = "ol" if ordered else "ul"
    attr = f' start="{start}"' if ordered and start != "1" else ""
    return f"<{tag}{attr}>\n" + "\n".join(out) + f"\n</{tag}>", i


def _blocks(lines: list[str]) -> str:
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = FENCE.match(line)
        if m:
            close = re.compile(r"^ {0,3}" + re.escape(m.group(1)[0]) + "{%d,}\\s*$" % len(m.group(1)))
            j = i + 1
            while j < n and not close.match(lines[j]):
                j += 1
            lang = f' data-lang="{html.escape(m.group(2))}"' if m.group(2) else ""
            code = html.escape("\n".join(lines[i + 1:j]), quote=False)
            out.append(f"<pre{lang}><code>{code}</code></pre>")
            i = j + 1
            continue
        m = HEADING.match(line)
        if m:
            level = len(m.group(1))
            out.append(f"<h{level}>{inline(m.group(2))}</h{level}>")
            i += 1
            continue
        if RULE.match(line):
            out.append("<hr>")
            i += 1
            continue
        if QUOTE.match(line):
            j, quoted = i, []
            while j < n and lines[j].strip() and (QUOTE.match(lines[j]) or not _starts_block(lines, j)):
                quoted.append(QUOTE.sub("", lines[j], count=1))
                j += 1
            out.append(f"<blockquote>\n{_blocks(quoted)}\n</blockquote>")
            i = j
            continue
        if _is_table(lines, i):
            width, j = len(_cells(line)), i + 2
            while j < n and lines[j].strip() and "|" in lines[j]:
                j += 1
            rows = [_row(text, "td", width) for text in lines[i + 2:j]]
            out.append(f'<div class="table"><table>\n<thead>{_row(line, "th", width)}</thead>\n<tbody>\n'
                       + "\n".join(rows) + "\n</tbody>\n</table></div>")
            i = j
            continue
        if ITEM.match(line):
            block, i = _list(lines, i)
            out.append(block)
            continue
        j = i + 1
        while j < n and lines[j].strip() and not _starts_block(lines, j):
            j += 1
        out.append("<p>" + inline("\n".join(part.strip() for part in lines[i:j])) + "</p>")
        i = j
    return "\n".join(out)


def md_to_html(text: str) -> str:
    return _blocks(text.expandtabs(4).splitlines())


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _live(part) -> bool:
    """Parts that change while a nebula runs (status chips, counts) rather than when
    someone edits the spec. They don't count as a change to the section."""
    return isinstance(part, dict) and ("chips" in part or "live" in part)


def _deliverable(item: dict) -> str:
    """One deliverable: its kind as a label, the phase number on the Overview, its text."""
    kind = "notice" if item["kind"] == "You'll notice" else item["kind"].lower()
    phase = f'<span class="ph">Phase {item["phase"]}</span> ' if item["phase"] else ""
    return (f'<li data-kind="{html.escape(kind)}"><span class="kind">{html.escape(item["kind"])}</span> '
            f'{phase}{inline(item["text"])}</li>')


def _keep_numbers(text: str) -> str:
    """Keeps a number on the same line as the word it counts ("2 deliverables", "40 min")."""
    return re.sub(r"(?<=\d) (?=[a-z])", "\u00a0", text)


def _part(part, key: str) -> str:
    """HTML for one part of a section: markdown, a collapsed {summary, body}, chips,
    {"live": markdown}, or {"deliverables": [{kind, text, phase}]} as labelled items."""
    if isinstance(part, str):
        return md_to_html(part)
    if "live" in part:
        return f'<div class="live">\n{md_to_html(part["live"])}\n</div>'
    if "deliverables" in part:
        return '<ul class="deliverables">\n' + "\n".join(map(_deliverable, part["deliverables"])) + "\n</ul>"
    if "chips" in part:
        return '<ul class="chips">\n' + "\n".join(
            f'<li><span class="chip" data-status="{html.escape(c["status"])}">'
            f'{html.escape(c["label"])}</span> {_keep_numbers(inline(c["text"]))}</li>' for c in part["chips"]) + "\n</ul>"
    return (f'<details data-key="{html.escape(key)}"><summary>{inline(part["summary"])}</summary>\n'
            f'{md_to_html(part["body"])}\n</details>')


def build_doc(page, comments: list[dict]) -> dict:
    """The page as JSON. `page(open_comments)`, given the open comment threads, returns
    {name, title, approval, fingerprint, phases, sections, needs_you}; each section's parts become `html`, with a
    `hash` of its own that leaves out live parts and sections, so a running nebula
    doesn't look edited."""
    data = page([c for c in comments if not c["resolved"]])
    sections = []
    for s in data["sections"]:
        parts = [(_part(p, f"{s['id']}-{i}"), _live(p)) for i, p in enumerate(s["parts"])]
        body = "\n".join(h for h, _ in parts)
        fixed = "" if s.get("live") else "\n".join(h for h, live in parts if not live)
        sections.append({**{k: s[k] for k in ("id", "kind", "parent", "path", "label")},
                         "html": body, "hash": _digest(fixed)})
    doc = {"name": data["name"], "title": data["title"], "approval": data["approval"],
           "fingerprint": data["fingerprint"], "phases": data.get("phases", []), "sections": sections,
           "needs_you": data.get("needs_you", [])}
    return {**doc, "hash": _digest(json.dumps(doc, sort_keys=True))}


# --------------------------------------------------------------------------
# Comments (comments.json in the nebula folder)
# --------------------------------------------------------------------------

def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _read(neb) -> dict:
    path = neb.dir / "comments.json"
    if not path.exists():
        return {"next": 1, "comments": []}
    try:
        data = json.loads(path.read_text())
        if not isinstance(data.get("comments"), list):
            raise ValueError("no comment list")
        return data
    except (ValueError, AttributeError) as e:
        raise ViewError(f"{path} is damaged ({e}); fix or remove it")


def _write(neb, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=neb.dir, prefix=".comments-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, neb.dir / "comments.json")


def _text(value, limit: int, what: str, required: bool = True) -> str:
    if not isinstance(value, str) or (required and not value.strip()):
        raise ViewError(f"{what} must be text" + (" and not empty" if required else ""))
    if len(value) > limit:
        raise ViewError(f"{what} is longer than {limit} characters")
    return value.strip()


def _update(neb, cid: str, change) -> dict:
    """Apply `change` to comment `cid` and save it."""
    with neb.lock():
        data = _read(neb)
        comment = next((c for c in data["comments"] if c["id"] == cid), None)
        if comment is None:
            raise ViewError(f"no comment {cid!r}")
        change(comment)
        _write(neb, data)
    return comment


def load_comments(neb) -> list[dict]:
    with neb.lock():
        return _read(neb)["comments"]


def add_comment(neb, body, quote="", section="", author="you", section_id="") -> dict:
    comment = {"id": "", "quote": _text(quote, MAX_QUOTE, "the quoted text", required=False),
               "section": _text(section, 500, "the section", required=False),
               "section_id": _text(section_id, 200, "the section id", required=False),
               "resolved": False,
               "thread": [{"author": author, "at": _now(), "body": _text(body, MAX_BODY, "a comment")}]}
    with neb.lock():
        data = _read(neb)
        comment["id"] = f"c{data.get('next', 1)}"
        data["next"] = data.get("next", 1) + 1
        data["comments"].append(comment)
        _write(neb, data)
    return comment


def visible_text(html_text: str) -> str:
    """The text the page shows for some HTML, as the page searches it for a quote:
    tags stripped, entities decoded, whitespace collapsed."""
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", html_text)).split())


def ask(neb, page, section_id: str, quote: str, body: str) -> dict:
    """Start a thread from the agent, a question for the person, on `quote` in the
    section `section_id` of the page that `page(open_comments)` builds."""
    section = next((s for s in page([])["sections"] if s["id"] == section_id), None)
    if section is None:
        raise ViewError(f"no section {section_id!r} on the page")
    shown = visible_text("\n".join(_part(p, f"{section_id}-{i}") for i, p in enumerate(section["parts"])
                                   if not _live(p)))
    if " ".join(_text(quote, MAX_QUOTE, "the quoted text").split()) not in shown:
        raise ViewError(f"the quote {quote!r} is not in the text the page shows for section "
                        f"{section_id!r} ({section['path']}); quote the words as the page shows them")
    return add_comment(neb, body, quote, section["path"], author="agent", section_id=section_id)


def add_reply(neb, cid: str, body, author="you") -> dict:
    entry = {"author": author, "at": _now(), "body": _text(body, MAX_BODY, "a reply")}
    return _update(neb, cid, lambda comment: comment["thread"].append(entry))


def set_resolved(neb, cid: str, resolved: bool) -> dict:
    return _update(neb, cid, lambda comment: comment.update(resolved=bool(resolved)))


def awaiting_agent(comment: dict) -> bool:
    """Open, and the person spoke last: the agent owes it an answer."""
    return not comment["resolved"] and comment["thread"][-1]["author"] != "agent"


def unsent(comment: dict) -> bool:
    """Awaiting the agent, with words the person hasn't sent it yet."""
    return awaiting_agent(comment) and comment.get("sent", 0) < len(comment["thread"])


# --------------------------------------------------------------------------
# Events: what the page asks of the agent (events.json in the nebula folder).
# The page appends them; `quasar view --wait` hands the undelivered ones to the
# agent's session and marks them delivered.
# --------------------------------------------------------------------------

def _read_events(neb) -> dict:
    path = neb.dir / "events.json"
    try:
        data = json.loads(path.read_text())
        if isinstance(data.get("events"), list):
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {"next": 1, "events": []}


def _write_events(neb, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=neb.dir, prefix=".events-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, neb.dir / "events.json")


def _append_event(neb, event: dict) -> dict:
    """Call with the nebula's lock held."""
    data = _read_events(neb)
    event = {"n": data.get("next", 1), "at": _now(), "delivered": None, **event}
    data["next"] = event["n"] + 1
    data["events"] = data["events"][-49:] + [event]
    _write_events(neb, data)
    return event


def load_events(neb) -> list[dict]:
    with neb.lock():
        return _read_events(neb)["events"]


def send_comments(neb) -> dict:
    """Hand every comment with unsent words to the agent, as one event."""
    with neb.lock():
        data = _read(neb)
        ids = []
        for comment in data["comments"]:
            if unsent(comment):
                comment["sent"] = len(comment["thread"])
                ids.append(comment["id"])
        if not ids:
            raise ViewError("no comment is waiting to be sent")
        _write(neb, data)
        return _append_event(neb, {"kind": "comments", "ids": ids})


# --------------------------------------------------------------------------
# What the person has seen (seen.json in the nebula folder): each section's hash
# and text when they last marked the page seen. It lives here rather than in the
# browser because the browser keeps storage per port, and the port changes each
# time the viewer starts.
# --------------------------------------------------------------------------

def load_seen(neb) -> dict | None:
    try:
        data = json.loads((neb.dir / "seen.json").read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_seen(neb, seen) -> int:
    if not isinstance(seen, dict) or not all(
            isinstance(v, dict) and isinstance(v.get("h"), str) and isinstance(v.get("t"), str)
            for v in seen.values()):
        raise ViewError("seen must map each section id to {h, t} text")
    fd, tmp = tempfile.mkstemp(dir=neb.dir, prefix=".seen-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(seen, f)
        f.write("\n")
    os.replace(tmp, neb.dir / "seen.json")
    return len(seen)


def record_approval(neb) -> dict:
    with neb.lock():
        return _append_event(neb, {"kind": "approved"})


def take_events(neb) -> list[dict]:
    """The undelivered events, now marked delivered."""
    with neb.lock():
        data = _read_events(neb)
        fresh = [e for e in data["events"] if not e.get("delivered")]
        if fresh:
            for e in fresh:
                e["delivered"] = _now()
            _write_events(neb, data)
        return fresh


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def listening(neb) -> bool:
    """True while a `quasar view --wait` is waiting for this nebula's events."""
    try:
        return _alive(json.loads((neb.dir / "listener.json").read_text())["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def wait_for_events(neb, poll: float = 1.0, alive=None, limit: float = WAIT_SECONDS):
    """Block until the page has events for the agent and return them. Returns []
    once `alive()` says the page's server has stopped, or None after `limit`
    seconds with nothing sent."""
    record = neb.dir / "listener.json"
    record.write_text(json.dumps({"pid": os.getpid(), "since": _now()}) + "\n")
    start = last_check = time.monotonic()
    try:
        while True:
            events = take_events(neb)
            if events:
                return events
            if alive and time.monotonic() - last_check > 10:
                last_check = time.monotonic()
                if not alive():
                    return []
            if time.monotonic() - start > limit:
                return None
            time.sleep(poll)
    finally:
        try:
            if json.loads(record.read_text()).get("pid") == os.getpid():
                record.unlink()
        except (OSError, ValueError):
            pass


def format_events(neb, events: list[dict]) -> str:
    """What `quasar view --wait` prints for the agent."""
    if events is None:
        return (f"Nothing was sent from the review page in {WAIT_SECONDS // 3600} hours, and it is "
                f"still open. Run `quasar view {neb.name} --wait` in the background again to keep "
                "listening.\n")
    if not events:
        return ("The review page closed, so nothing is listening any more. Run "
                f"`quasar view {neb.name} --wait` again after reopening it.")
    out = []
    comments = {c["id"]: c for c in load_comments(neb)}
    for e in events:
        if e["kind"] == "approved":
            out.append(f"event {e['n']}: the user approved the nebula at {e['at']}. Start "
                       f"the quasar:run skill for {neb.name} now.")
        elif e["kind"] == "comments":
            shown = [comments[i] for i in e["ids"] if i in comments]
            out.append(f"event {e['n']}: the user sent {len(shown)} comment"
                       f"{'' if len(shown) == 1 else 's'} at {e['at']}. Address them "
                       "(show skill, section 3), then listen again.")
            out.append(format_comments(shown).rstrip())
    return "\n".join(out) + "\n"


def format_comments(comments: list[dict]) -> str:
    out = []
    for c in comments:
        out.append(f"{c['id']}  {'resolved' if c['resolved'] else 'open'}  {c['section']}".rstrip())
        if c["quote"]:
            out += ["    > " + line for line in c["quote"].splitlines() if line.strip()]
        for entry in c["thread"]:
            first, *rest = entry["body"].splitlines() or [""]
            out.append(f"    {entry['author']} ({entry['at']}): {first}")
            out += ["      " + line for line in rest]
        out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------

def make_server(neb, page, approve, port: int = 0) -> ThreadingHTTPServer:
    """A server on 127.0.0.1 for one nebula: `page` builds the page (see build_doc)
    and `approve(fingerprint)` records a person's approval of the spec whose
    fingerprint the page showed, raising Conflict if it has changed since.
    `server.last_request` is the time of the latest request."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def local(self, post: bool) -> bool:
            """Refuse other sites: pages elsewhere can't read or post here. A POST must
            come from this page, which browsers say in its Origin header; scripts send
            none unless told to."""
            hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (
                (origin is None and not post) or origin in {f"http://{h}" for h in hosts})

        def send(self, code: int, body, kind: str = "application/json") -> None:
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def handle_one(self, work, post: bool = False) -> None:
            self.server.last_request = time.monotonic()
            if not self.local(post):
                self.send(403, {"error": "this page only answers its own address"})
                return
            try:
                work()
            except Conflict as e:
                self.send(409, {"error": str(e)})
            except ViewError as e:
                self.send(400, {"error": str(e)})
            except BrokenPipeError:
                pass
            except Exception as e:   # the spec may be mid-edit; keep serving
                self.send(500, {"error": f"{type(e).__name__}: {e}"})

        def do_GET(self) -> None:
            self.handle_one(self.get)

        def do_POST(self) -> None:
            self.handle_one(self.post, post=True)

        def get(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/":
                self.send(200, PAGE.read_text().replace("{{name}}", html.escape(neb.name)), "text/html")
            elif path == "/api/ping":
                self.send(200, {"nebula": neb.name, "dir": str(neb.dir)})
            elif path == "/api/doc":
                self.send(200, build_doc(page, load_comments(neb)))
            elif path == "/api/seen":
                self.send(200, {"seen": load_seen(neb)})
            elif path == "/api/state":
                comments = load_comments(neb)
                self.send(200, {"hash": build_doc(page, comments)["hash"], "comments": comments,
                                "listening": listening(neb), "events": load_events(neb)[-20:]})
            else:
                self.send(404, {"error": "not found"})

        def post(self) -> None:
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                raise ViewError("send JSON")
            parts = self.path.strip("/").split("/")
            length = int(self.headers.get("Content-Length") or 0)
            if length > (MAX_SEEN if parts == ["api", "seen"] else 200_000):
                raise ViewError("too large")
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                raise ViewError("send JSON")
            if not isinstance(data, dict):
                raise ViewError("send a JSON object")
            if parts == ["api", "approve"]:
                fingerprint = data.get("fingerprint")
                if not isinstance(fingerprint, str):
                    raise ViewError("send the fingerprint of the spec the page showed")
                approval = approve(fingerprint)
                record_approval(neb)
                self.send(200, approval)
            elif parts == ["api", "seen"]:
                self.send(200, {"sections": save_seen(neb, data.get("seen"))})
            elif parts == ["api", "send"]:
                self.send(200, send_comments(neb))
            elif parts == ["api", "comments"]:
                self.send(200, add_comment(neb, data.get("body"), data.get("quote", ""),
                                           data.get("section", ""), section_id=data.get("section_id", "")))
            elif len(parts) == 4 and parts[:2] == ["api", "comments"] and parts[3] == "reply":
                self.send(200, add_reply(neb, parts[2], data.get("body")))
            elif len(parts) == 4 and parts[:2] == ["api", "comments"] and parts[3] == "resolve":
                self.send(200, set_resolved(neb, parts[2], data.get("resolved", True)))
            else:
                self.send(404, {"error": "not found"})

    server = LoopbackServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.last_request = time.monotonic()
    return server


def url_of(port: int) -> str:
    return f"http://127.0.0.1:{port}/"


def running(neb) -> dict | None:
    """The recorded server for this nebula, as {pid, port, url}, if it answers."""
    try:
        info = json.loads((neb.dir / "view.json").read_text())
        with urllib.request.urlopen(url_of(info["port"]) + "api/ping", timeout=2) as r:
            if json.load(r).get("dir") != str(neb.dir):
                return None
        return {"pid": info["pid"], "port": info["port"], "url": url_of(info["port"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def serve(neb, page, approve, port: int = 0, idle: float = IDLE_SECONDS) -> None:
    """Serve until nothing has asked for `idle` seconds, or the process is stopped."""
    server = make_server(neb, page, approve, port)
    record = neb.dir / "view.json"
    record.write_text(json.dumps({"pid": os.getpid(), "port": server.server_port}) + "\n")

    def watch() -> None:
        while time.monotonic() - server.last_request < idle:
            time.sleep(min(idle, 5))
        server.shutdown()

    threading.Thread(target=watch, daemon=True).start()
    print(url_of(server.server_port), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        try:
            if json.loads(record.read_text()).get("pid") == os.getpid():   # not a newer server's
                record.unlink()
        except (OSError, ValueError):
            pass
