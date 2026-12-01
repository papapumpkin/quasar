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
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IDLE_SECONDS = 30 * 60     # the server stops this long after the last request
MAX_BODY = 10_000          # characters in one comment or reply
MAX_QUOTE = 4_000
PAGE = Path(__file__).with_name("view.html")


class ViewError(Exception):
    pass


# --------------------------------------------------------------------------
# Markdown to HTML (the subset nebulas use; raw HTML is always escaped)
# --------------------------------------------------------------------------

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)")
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
    text = re.sub(r"(?<![\w/:.\x00])https?://[^\s<]*[^\s<.,;:!?)\]]",
                  lambda m: keep(f'<a href="{html.escape(html.unescape(m.group(0)))}" target="_blank" '
                                 f'rel="noopener">{m.group(0)}</a>'), text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"(?<!\w)_(?=\S)([^_\n]+?)(?<=\S)_(?!\w)", r"<em>\1</em>", text)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", text)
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
        box = ""
        task = re.match(r"^\[([ xX])\]\s+", body[0]) if body else None
        if task:
            body[0] = body[0][task.end():]
            box = f'<input type="checkbox" disabled{" checked" if task.group(1) != " " else ""}> '
        inner = _blocks(body)
        if not loose:
            inner = re.sub(r"^<p>(.*?)</p>", r"\1", inner, count=1, flags=re.S)
        out.append(f"<li>{box}{inner}</li>")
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
            head = _cells(line)
            rows, j = [], i + 2
            while j < n and lines[j].strip() and "|" in lines[j]:
                rows.append(_cells(lines[j]))
                j += 1
            table = ["<table>", "<thead><tr>"] + [f"<th>{inline(c)}</th>" for c in head] + \
                    ["</tr></thead>", "<tbody>"]
            for row in rows:
                row = (row + [""] * len(head))[:len(head)]
                table += ["<tr>"] + [f"<td>{inline(c)}</td>" for c in row] + ["</tr>"]
            out.append('<div class="table">' + "\n".join(table + ["</tbody>", "</table>"]) + "</div>")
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


# --------------------------------------------------------------------------
# Dependency graph
# --------------------------------------------------------------------------

def graph_svg(graph: dict) -> str:
    """Phases as boxes, left to right by dependency depth. `graph` has `order`
    (phase ids), `deps` (id -> ids it depends on) and `status` (id -> status)."""
    order, deps, status = graph["order"], graph["deps"], graph["status"]
    depth: dict[str, int] = {}

    def level(pid: str, seen: tuple = ()) -> int:
        if pid not in depth:
            if pid in seen:
                return 0
            depth[pid] = 1 + max((level(d, seen + (pid,)) for d in deps[pid] if d in deps), default=-1)
        return depth[pid]

    columns: dict[int, list[str]] = {}
    for pid in order:
        columns.setdefault(level(pid), []).append(pid)
    longest = max(len(pid) for pid in order)
    width, height, gap_x, gap_y = min(longest, 30) * 7.4 + 28, 34, 56, 12
    total_h = max(len(col) for col in columns.values()) * (height + gap_y) - gap_y
    total_w = len(columns) * (width + gap_x) - gap_x
    place: dict[str, tuple[float, float]] = {}
    for col, pids in columns.items():
        top = (total_h - (len(pids) * (height + gap_y) - gap_y)) / 2
        for row, pid in enumerate(pids):
            place[pid] = (col * (width + gap_x), top + row * (height + gap_y))
    parts = [f'<svg viewBox="-2 -2 {total_w + 4:.0f} {total_h + 4:.0f}" width="{total_w + 4:.0f}" '
             f'height="{total_h + 4:.0f}" role="img" aria-label="Phase dependencies">',
             '<defs><marker id="arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" '
             'markerHeight="7" orient="auto"><path d="M0 0 8 4 0 8z"/></marker></defs>']
    for pid in order:
        x2, y2 = place[pid]
        for dep in deps[pid]:
            if dep in place:
                x1, y1 = place[dep][0] + width, place[dep][1] + height / 2
                bend = gap_x / 2
                parts.append(f'<path class="edge" marker-end="url(#arrow)" d="M{x1:.1f} {y1:.1f} '
                             f'C{x1 + bend:.1f} {y1:.1f} {x2 - bend:.1f} {y2 + height / 2:.1f} '
                             f'{x2 - 1:.1f} {y2 + height / 2:.1f}"/>')
    for pid in order:
        x, y = place[pid]
        label = pid if len(pid) <= 30 else pid[:29] + "…"
        parts.append(f'<g class="node {html.escape(status.get(pid, "pending"))}">'
                     f'<title>{html.escape(pid)}: {html.escape(status.get(pid, "pending"))}</title>'
                     f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{height}" rx="6"/>'
                     f'<text x="{x + width / 2:.1f}" y="{y + height / 2 + 4:.1f}" '
                     f'text-anchor="middle">{html.escape(label)}</text></g>')
    return '<figure class="graph">' + "".join(parts) + "</svg></figure>"


def build_doc(document) -> dict:
    """`document()` returns (title, markdown, graph or None)."""
    title, markdown, graph = document()
    body = md_to_html(markdown)
    if graph:
        body = body.replace("</table></div>", "</table></div>\n" + graph_svg(graph), 1)
    return {"title": title, "html": body, "hash": hashlib.sha256(body.encode()).hexdigest()[:16]}


# --------------------------------------------------------------------------
# Comments (comments.json in the nebula folder)
# --------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _find(data: dict, cid: str) -> dict:
    for c in data["comments"]:
        if c["id"] == cid:
            return c
    raise ViewError(f"no comment {cid!r}")


def load_comments(neb) -> list[dict]:
    with neb.lock():
        return _read(neb)["comments"]


def add_comment(neb, body, quote="", section="", author="you") -> dict:
    comment = {"id": "", "quote": _text(quote, MAX_QUOTE, "the quoted text", required=False),
               "section": _text(section, 500, "the section", required=False), "resolved": False,
               "thread": [{"author": author, "at": _now(), "body": _text(body, MAX_BODY, "a comment")}]}
    with neb.lock():
        data = _read(neb)
        comment["id"] = f"c{data.get('next', 1)}"
        data["next"] = data.get("next", 1) + 1
        data["comments"].append(comment)
        _write(neb, data)
    return comment


def add_reply(neb, cid: str, body, author="you") -> dict:
    entry = {"author": author, "at": _now(), "body": _text(body, MAX_BODY, "a reply")}
    with neb.lock():
        data = _read(neb)
        comment = _find(data, cid)
        comment["thread"].append(entry)
        _write(neb, data)
    return comment


def set_resolved(neb, cid: str, resolved: bool) -> dict:
    with neb.lock():
        data = _read(neb)
        comment = _find(data, cid)
        comment["resolved"] = bool(resolved)
        _write(neb, data)
    return comment


def delete_comment(neb, cid: str) -> None:
    with neb.lock():
        data = _read(neb)
        data["comments"].remove(_find(data, cid))
        _write(neb, data)


def format_comments(comments: list[dict]) -> str:
    out = []
    for c in comments:
        out.append(f"{c['id']}  {'resolved' if c['resolved'] else 'open'}  "
                   f"{c['section'] or '(whole nebula)'}")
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

def make_server(neb, document, port: int = 0) -> ThreadingHTTPServer:
    """A server on 127.0.0.1 for one nebula. `server.last_request` is the time
    of the latest request."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "quasar-view"

        def log_message(self, *args) -> None:
            pass

        def local(self) -> bool:
            """Refuse other sites: pages elsewhere can't read or post here."""
            hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (
                origin is None or origin in {f"http://{h}" for h in hosts})

        def send(self, code: int, body, kind: str = "application/json") -> None:
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def handle_one(self, work) -> None:
            self.server.last_request = time.monotonic()
            if not self.local():
                self.send(403, {"error": "this page only answers its own address"})
                return
            try:
                work()
            except ViewError as e:
                self.send(400, {"error": str(e)})
            except BrokenPipeError:
                pass
            except Exception as e:   # the spec may be mid-edit; keep serving
                self.send(500, {"error": f"{type(e).__name__}: {e}"})

        def do_GET(self) -> None:
            self.handle_one(self.get)

        def do_POST(self) -> None:
            self.handle_one(self.post)

        def get(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/":
                page = PAGE.read_text().replace("{{name}}", html.escape(neb.name))
                self.send(200, page, "text/html")
            elif path == "/api/ping":
                self.send(200, {"nebula": neb.name, "dir": str(neb.dir)})
            elif path == "/api/doc":
                self.send(200, build_doc(document))
            elif path == "/api/state":
                self.send(200, {"hash": build_doc(document)["hash"], "comments": load_comments(neb)})
            else:
                self.send(404, {"error": "not found"})

        def post(self) -> None:
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                raise ViewError("send JSON")
            length = int(self.headers.get("Content-Length") or 0)
            if length > 200_000:
                raise ViewError("too large")
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                raise ViewError("send JSON")
            if not isinstance(data, dict):
                raise ViewError("send a JSON object")
            parts = self.path.strip("/").split("/")
            if parts == ["api", "comments"]:
                self.send(200, add_comment(neb, data.get("body"), data.get("quote", ""),
                                           data.get("section", "")))
            elif len(parts) == 4 and parts[:2] == ["api", "comments"] and parts[3] == "reply":
                self.send(200, add_reply(neb, parts[2], data.get("body")))
            elif len(parts) == 4 and parts[:2] == ["api", "comments"] and parts[3] == "resolve":
                self.send(200, set_resolved(neb, parts[2], data.get("resolved", True)))
            elif len(parts) == 4 and parts[:2] == ["api", "comments"] and parts[3] == "delete":
                delete_comment(neb, parts[2])
                self.send(200, {})
            else:
                self.send(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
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


def serve(neb, document, port: int = 0, idle: float = IDLE_SECONDS) -> None:
    """Serve until nothing has asked for `idle` seconds, or the process is stopped."""
    server = make_server(neb, document, port)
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
        with_pid = None
        try:
            with_pid = json.loads(record.read_text()).get("pid")
        except (OSError, ValueError):
            pass
        if with_pid == os.getpid():
            record.unlink(missing_ok=True)
