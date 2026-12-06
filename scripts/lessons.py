"""The repository's lessons file: its path, its format and the checks behind
`quasar.py lessons`.

The file lives under QUASAR_HOME, beside the repository's nebula folders, and holds
three short lists: `## Lessons` (each seen in at least two nebulas), `## Watching`
(observations seen in one so far) and `## Ideas` (the dreamer's ideas worth testing,
each naming the nebula whose dream produced it). The checks here are the rule against
over-remembering; nothing in this module writes the file.
"""

from __future__ import annotations

import re
from pathlib import Path

import quasar

MAX_ENTRIES = 15
MAX_IDEAS = 10
MAX_WORDS = 60
COMPARE = " | compare: "

# title: (key, id prefix, nebulas the seen list must name, most entries)
SECTIONS = {"Lessons": ("lessons", "L", 2, MAX_ENTRIES), "Watching": ("watching", "W", 1, MAX_ENTRIES),
            "Ideas": ("ideas", "I", 1, MAX_IDEAS)}
TITLE_OF = {key: title for title, (key, *_) in SECTIONS.items()}
TITLE_OF_PREFIX = {prefix: title for title, (_, prefix, *_) in SECTIONS.items()}
HEADING_OF = {key: f"## {title}" for key, title in TITLE_OF.items()}
ALLOWED = ", ".join(f"'## {t}'" for t in list(SECTIONS)[:-1]) + f" and '## {list(SECTIONS)[-1]}'"
ENTRY_RE = re.compile(r"- \[([^\]\s]+)\] (.*)")
ID_RE = re.compile(r"([A-Z])(\d+)")
SEEN_RE = re.compile(r"\(seen:([^()]*)\)\s*$")


def lessons_path(repo: Path) -> Path:
    """Where the repository's lessons file lives (it may not exist)."""
    return quasar.quasar_home() / quasar.repo_key(repo) / "lessons.md"


def nebula_names(repo: Path) -> set[str]:
    """The repository's nebulas: folders beside the lessons file that hold a nebula.md."""
    root = quasar.quasar_home() / quasar.repo_key(repo)
    if not root.is_dir():
        return set()
    return {d.name for d in root.iterdir() if (d / "nebula.md").is_file()}


def _read(text: str) -> tuple[list[dict], list[tuple[int, str, str]]]:
    """Entries with their raw lines, and format errors as (line, id or "-", message)."""
    errors: list[tuple[int, str, str]] = []
    entries: list[dict] = []
    seen_headings: set[str] = set()
    section: str | None = None     # None: before the first heading; "": an unknown heading
    current: dict | None = None
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("## ") or line.rstrip() == "##":
            current = None
            title = line[2:].strip()
            if title not in SECTIONS:
                errors.append((n, "-", f"unknown heading '{line.strip()}': only {ALLOWED} are allowed; "
                                       "move its entries under one of them"))
                section = ""
                continue
            if title in seen_headings:
                errors.append((n, "-", f"'## {title}' appears twice: merge the two sections into one"))
            seen_headings.add(title)
            section = SECTIONS[title][0]
            continue
        if section is None or section == "":
            continue
        if not line.strip():
            current = None
            continue
        if line.startswith("- "):
            m = ENTRY_RE.fullmatch(line)
            current = {"id": m.group(1) if m else "-", "section": section, "line": n,
                       "raw": [line], "ok": bool(m), "body": m.group(2) if m else ""}
            entries.append(current)
            if not m:
                prefix = SECTIONS[TITLE_OF[section]][1]
                errors.append((n, "-", f"malformed entry: start it with '- [{prefix}<number>] ' "
                                       "followed by its text"))
            continue
        if current is not None and line[:1].isspace():
            current["raw"].append(line)
            continue
        errors.append((n, "-", "line is not part of an entry: start an entry with '- [<id>] ', indent "
                               "it by two spaces to continue the entry above (with no blank line "
                               "between), or remove it"))

    ids: dict[str, int] = {}
    counts = dict.fromkeys(TITLE_OF, 0)
    for e in entries:
        key = e["section"]
        counts[key] += 1
        title = TITLE_OF[key]
        _, prefix, need, cap = SECTIONS[title]
        n, eid = e["line"], e["id"]
        if counts[key] == cap + 1:
            errors.append((n, eid, f"more than {cap} entries under '## {title}': remove or "
                                   f"merge entries until at most {cap} remain"))
        e["text"], e["seen"] = "", []
        if not e["ok"]:
            continue
        joined = " ".join(part.strip() for part in [e["body"], *e["raw"][1:]]).strip()
        m = ID_RE.fullmatch(eid)
        if not m or m.group(1) != prefix:
            other = TITLE_OF_PREFIX.get(m.group(1)) if m else None
            move = f", or move the entry to '## {other}'" if other else ""
            errors.append((n, eid, f"id '{eid}' is under '## {title}': use {prefix}<number> here{move}"))
        if eid in ids:
            errors.append((n, eid, f"duplicate id '{eid}' (first on line {ids[eid]}): give this "
                                   "entry an id no other entry uses"))
        else:
            ids[eid] = n
        s = SEEN_RE.search(joined)
        if not s:
            e["text"] = joined
            errors.append((n, eid, "no seen list: end the entry with '(seen: <nebula>, <nebula>)'"))
        else:
            e["text"] = joined[:s.start()].strip()
            if not e["text"]:
                errors.append((n, eid, "add text before the evidence list"))
            e["seen"] = list(dict.fromkeys(x.strip() for x in s.group(1).split(",") if x.strip()))
            if len(e["seen"]) < need:
                if key == "lessons":
                    errors.append((n, eid, f"a lesson needs evidence from {need} different nebulas "
                                           f"and its seen list names {len(e['seen'])}: add the other "
                                           "nebula, or move it to '## Watching' as a W entry"))
                else:
                    errors.append((n, eid, "the seen list is empty: name the nebula where it was seen"))
        if key == "ideas" and e["text"] and COMPARE not in e["text"]:
            errors.append((n, eid, f"an idea has the shape '<hypothesis>{COMPARE}<variants>': add "
                                   f"'{COMPARE.strip()} ' after the hypothesis, followed by what an "
                                   "experiment would compare"))
        words = len(e["text"].split())
        if words > MAX_WORDS:
            errors.append((n, eid, f"the text is {words} words, over the {MAX_WORDS}-word limit: "
                                   "shorten it"))
    errors.sort(key=lambda err: err[0])
    return entries, errors


def parse(text: str) -> tuple[list[dict], list[tuple[int, str, str]]]:
    """Entries {"id", "section", "text", "seen", "line"} and format errors as
    (line, id or "-", message). The seen names are not checked against nebulas here."""
    entries, errors = _read(text)
    return [{k: e[k] for k in ("id", "section", "text", "seen", "line")} for e in entries], errors


def check(path: str | Path, nebula_names: set[str]) -> list[str]:
    """Every rule the file breaks, as '<path>:<line>: <id or ->: <what to fix>' lines,
    with the path written as given."""
    entries, errors = parse(Path(path).read_text())
    for e in entries:
        for name in e["seen"]:
            if name not in nebula_names:
                errors.append((e["line"], e["id"], f"'{name}' in the seen list is not a nebula of this "
                                                    "repository: use a nebula folder name "
                                                    "(quasar.py list)"))
    errors.sort(key=lambda err: err[0])
    return [f"{path}:{n}: {eid}: {msg}" for n, eid, msg in errors]


def summary(path: Path) -> str:
    """The ok line for a valid file."""
    entries, _ = parse(path.read_text())
    return "ok: " + ", ".join(f"{sum(e['section'] == key for e in entries)} {key}" for key in TITLE_OF)


def show(path: Path, every: bool = False) -> str:
    """The Lessons entries (and with `every`, the Watching and Ideas entries too) as they
    are in a valid file, for an agent to read."""
    entries, _ = _read(path.read_text())
    keys = list(TITLE_OF) if every else ["lessons"]
    blocks = []
    for key in keys:
        lines = [HEADING_OF[key]]
        for e in entries:
            if e["section"] == key:
                lines.extend(e["raw"])
        if len(lines) == 1:
            lines.append("(none)")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
