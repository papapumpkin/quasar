"""Spec text: frontmatter, `## ` sections, fenced code and Decisions worth reviewing entries.

Frontmatter is a small YAML subset: scalars, inline lists and block lists."""

from __future__ import annotations

import re

from quasar_core import core


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        return inner.replace('\\"', '"') if value[0] == '"' else inner.replace("''", "'")
    return value


def _split_inline_list(body: str) -> list[str]:
    items, buf, quote = [], "", None
    for ch in body:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf += ch
        elif ch == ",":
            items.append(buf)
            buf = ""
        else:
            buf += ch
    if buf.strip():
        items.append(buf)
    return [_unquote(i) for i in items if i.strip()]


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Return (frontmatter dict, body). Supports `key: value`, `key: [a, b]`
    and `key:` followed by `  - item` lines. Comments start with ` #`."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise core.QuasarError("frontmatter opened with '---' but never closed")
    data: dict = {}
    key = None
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s+-\s?(.*)$", raw) or re.match(r"^-\s(.*)$", raw)
        if item and key is not None:
            if not isinstance(data.get(key), list):
                data[key] = []
            data[key].append(_unquote(item.group(1)))
            continue
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", raw)
        if not m:
            raise core.QuasarError(f"cannot parse frontmatter line: {raw!r}")
        key, value = m.group(1), m.group(2).strip()
        if value.startswith("#"):
            value = ""
        elif value and value[0] not in "\"'":
            value = re.sub(r"\s+#.*$", "", value)
        if value.startswith("[") and value.endswith("]"):
            data[key] = _split_inline_list(value[1:-1])
        elif value == "":
            data[key] = []
        else:
            data[key] = _unquote(value)
    return data, "\n".join(lines[end + 1:])


def code_marked(body: str):
    """Yield each line of `body` with whether it is fenced code (fences included)."""
    fence = None
    for line in body.splitlines():
        m = re.match(r"^\s{0,3}(`{3,}(?=[^`]*$)|~{3,})", line)   # ```` `x` ```` is not a fence
        if fence is None and m:
            fence = m.group(1)
        elif fence is None:
            yield line, False
            continue
        elif (m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence)
              and not line[m.end():].strip()):   # a line with an info string never closes
            fence = None
        yield line, True


def section_list(body: str) -> list[tuple[str, str]]:
    """The body's `## ` sections in order, as (heading, text). Text before the first
    heading comes first, under the heading "". Headings in fenced code don't count."""
    out: list[tuple[str, list[str]]] = [("", [])]
    for line, code in code_marked(body):
        m = None if code else re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            out.append((m.group(1).strip(), []))
        else:
            out[-1][1].append(line)
    return [(h, "\n".join(t).strip()) for h, t in out if h or "".join(t).strip()]


def sections(body: str) -> dict[str, str]:
    return {h.lower(): text for h, text in section_list(body) if h}


WORTH_REVIEWING = "decisions worth reviewing"
WORTH_REVIEWING_LABELS = ("Assumed", "Why", "Instead", "To reverse")


def worth_reviewing(text: str) -> list[tuple[str, dict[str, str]]]:
    """The entries of a `## Decisions worth reviewing` section, as (name, values by
    label). An entry is a top-level `- ` bullet, named by its bold text or else its
    first line; a value runs over the more deeply indented lines below its label."""
    label = re.compile(rf"(\s+)[-*+]\s+({'|'.join(WORTH_REVIEWING_LABELS)}):(.*)")
    entries: list[tuple[list[str], dict[str, list[str]]]] = []
    into: list[str] | None = None   # the name or value that a continuation line extends
    depth = 0                       # how far the bullet that `into` belongs to is indented
    for line, code in code_marked(text):
        indent = len(line) - len(line.lstrip())
        if not code and (top := re.match(r"-(?:\s+(.*))?$", line)):
            into, depth = [top.group(1) or ""], 0
            entries.append((into, {}))
        elif not code and entries and (m := label.match(line)):
            into, depth = entries[-1][1].setdefault(m.group(2), []), indent
            into.append(m.group(3))
        elif not code and line.strip() and (not indent or (
                re.match(r"\s+[-*+]\s", line) and (indent <= depth or not depth))):
            into = None             # other text, or a bullet beside the label
        elif into is not None:
            into.append(line)
    out = []
    for n, (head, values) in enumerate(entries, 1):
        bold = re.search(r"\*\*(.+?)\*\*", " ".join(part.strip() for part in head))
        out.append((bold.group(1) if bold else head[0].strip() or f"entry {n}",
                    {k: " ".join(" ".join(v).split()) for k, v in values.items()}))
    return out


def as_list(value) -> list[str]:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]
