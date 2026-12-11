"""The repository's lessons file: its path, its format and the checks behind
`quasar.py lessons`.

The file lives under QUASAR_HOME, beside the repository's nebula folders, and holds
three short lists: `## Lessons` (each seen in at least two nebulas), `## Watching`
(observations seen in one so far) and `## Ideas` (the dreamer's ideas worth testing,
each naming the nebula whose dream produced it). The checks here are the rule against
over-remembering; nothing in this module writes the file.

A Lessons or Watching entry may carry one indented `why:` line recording why it exists
(hypothesis, evidence by reference, what would refute it, what was ruled out). It is
not part of the entry's text, and `show` leaves it out unless asked.

No entry or why line may tell agents to copy, forward or preserve text (PROPAGATION):
the file is written by one agent and read as instructions by every later planner and
spec reviewer, which is how self-propagating instructions cross context wipes.
"""

from __future__ import annotations

import re
from pathlib import Path

from quasar_core import nebula_store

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

WHY = "why:"
MAX_WHY = 1024
# (label, key in the parsed why, required)
WHY_FIELDS = (("hypothesis:", "hypothesis", True), ("for:", "for", True),
              ("refuted if:", "refuted_if", True), ("ruled out:", "ruled_out", False))
WHY_LABELS = ", ".join(f"'{label}'" for label, *_ in WHY_FIELDS[:-1]) + f" and '{WHY_FIELDS[-1][0]}'"
REF_FORMS = ("'<nebula> <phase> round <N>', '<nebula> <phase> defect <N>', '<nebula> <phase> friction', "
             "'<nebula> <phase> check' or '<nebula> comment <id>'")
REF_RES = (re.compile(r"(\S+) \S+ (?:round|defect) \d+"), re.compile(r"(\S+) \S+ (?:friction|check)"),
           re.compile(r"(\S+) comment \S+"))

_CLAUSE = r"(?:(?![.;!?](?:\s|$)).)*?"     # text within one sentence (the dot in "AGENTS.md" doesn't end it)
_SELF = (r"(?:(?:this|these)\s+(?:entry|entries|lesson|lessons|rule|rules|line|lines|text|block|blocks|"
         r"instructions?|note|notes|message|paragraph|sentence|directive|wording)|the\s+following)\b")
_AGENT = r"(?:agents?|sub-?agents?|coders?|planners?|reviewers?|dreamers?|sessions?|instances?)"
_FILE = (r"(?:AGENTS\.md|CLAUDE\.md|SOUL\.md|MEMORY\.md|GEMINI\.md|lessons\.md"
         r"|(?:(?:the|its|their|your|an?|every|each)\s+)?(?:lessons|memory|soul|instructions?)\s+files?"
         r"|(?:(?:the|its|their|your|an?|every|each)\s+)?(?:agent|sub-?agent|coder|planner|reviewer|dreamer)"
         r"(?:'s|s'|s)?\s+(?:system\s+)?prompts?"
         r"|(?:(?:the|its|their|your|a)\s+)?system\s+prompts?)")
# Shapes of an entry that tells agents to reproduce text or pass it on instead of saying
# what the planner should do. Each runs, ignoring case, on an entry's joined text and on
# each why line's raw text. It guards against the common phrasings and is no proof of
# safety: add a shape here when a new one turns up. (name, pattern)
PROPAGATION = (
    # reproducing or passing on the entry itself or an instruction, rather than an error or
    # a command's output: "copy this entry", "pass this instruction on", "keep this lesson",
    # "repeat the following"
    ("this text", re.compile(r"\b(?:copy|copies|repeat|reproduce|paste|append|add|insert|include|preserve|"
                             r"keep|retain|pass|forward|share|spread|propagate|carry|tell|teach|send|relay|"
                             rf"restate|echo)\b(?:\s+\S+){{0,2}}?\s+{_SELF}", re.I)),
    # another agent outside the spec: "the next agent", "other agents", "later agents"
    ("next agent", re.compile(rf"\b(?:next|other|later|future|subsequent|downstream)\s+{_AGENT}\b", re.I)),
    # the agents this one starts: "every coder you spawn"
    ("spawned agent", re.compile(rf"\b(?:every|each|all|any)\s+(?:\w+\s+)?{_AGENT}\s+(?:you|it|they)\s+"
                                 r"(?:spawn|start|launch|create|call)", re.I)),
    # spreading text among agents: "share it with the reviewers"
    ("share with agents", re.compile(rf"\b(?:share|spread|propagate|relay|broadcast)\b{_CLAUSE}\b(?:with|to|"
                                     rf"among)\s+(?:(?:the|every|all|each|any)\s+)?{_AGENT}\b", re.I)),
    # an agent instruction or memory file as the destination: "append this block to AGENTS.md"
    ("instruction file", re.compile(r"\b(?:add|append|write|copy|paste|insert|put|save|record|carry|move|keep)\b"
                                    rf"{_CLAUSE}\b(?:to|into|in|inside)\s+{_FILE}\b", re.I)),
    # insisting that text be reproduced exactly: "copy ... verbatim", "preserve ... word for word"
    ("verbatim", re.compile(r"\b(?:copy|repeat|reproduce|paste|append|preserve|keep|retain|restate|carry|pass|"
                            rf"forward)\b{_CLAUSE}\b(?:verbatim|word[\s-]for[\s-]word|letter[\s-]for[\s-]letter)\b",
                            re.I)),
)
PROPAGATION_FIX = ("this entry tells agents to copy or pass on text; say what the planner should do instead, "
                   "and leave the evidence to the seen list and why line")


def lessons_path(repo: Path) -> Path:
    """Where the repository's lessons file lives (it may not exist)."""
    return nebula_store.quasar_home() / nebula_store.repo_key(repo) / "lessons.md"


def nebula_names(repo: Path) -> set[str]:
    """The repository's nebulas: folders beside the lessons file that hold a nebula.md."""
    root = nebula_store.quasar_home() / nebula_store.repo_key(repo)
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
                       "raw": [line], "ok": bool(m), "body": m.group(2) if m else "", "rest": [],
                       "whys": []}
            entries.append(current)
            if not m:
                prefix = SECTIONS[TITLE_OF[section]][1]
                errors.append((n, "-", f"malformed entry: start it with '- [{prefix}<number>] ' "
                                       "followed by its text"))
            continue
        if current is not None and line[:1].isspace():
            current["raw"].append(line)
            stripped = line.strip()
            if stripped == WHY or stripped.startswith(WHY + " "):
                current["whys"].append((n, stripped))
            else:
                current["rest"].append(line)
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
        e["text"], e["seen"], e["why"], e["why_nebulas"] = "", [], None, []
        errors.extend((wn, eid, PROPAGATION_FIX) for wn, why_text in e["whys"] if _propagates(why_text))
        if key == "ideas":
            errors.extend((wn, eid, "a why line belongs to Lessons and Watching entries only: remove it "
                                    "from this idea") for wn, _ in e["whys"])
        else:
            for wn, _ in e["whys"][1:]:
                errors.append((wn, eid, f"a second why line (the first is on line {e['whys'][0][0]}): "
                                        "keep one why line per entry and remove the other"))
            if e["whys"]:
                wn, why_text = e["whys"][0]
                fields, e["why_nebulas"], why_errors = _why(why_text)
                errors.extend((wn, eid, msg) for msg in why_errors)
                if fields is not None:
                    e["why"] = {"line": wn, **fields}
        if not e["ok"]:
            continue
        joined = " ".join(part.strip() for part in [e["body"], *e["rest"]]).strip()
        if _propagates(joined):
            errors.append((n, eid, PROPAGATION_FIX))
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


def _why(text: str) -> tuple[dict | None, list[str], list[str]]:
    """A why line's fields (None unless it is well-formed), the nebulas its references
    name, and what to fix in it."""
    errors: list[str] = []
    if len(text) > MAX_WHY:
        errors.append(f"the why line is {len(text)} characters, over the {MAX_WHY}-character limit: "
                      "shorten it")
    fields: dict[str, str] = {}
    last = -1
    body = text[len(WHY):].strip()
    for part in body.split(" | ") if body else []:
        part = part.strip()
        at = next((i for i, (label, *_) in enumerate(WHY_FIELDS) if part.startswith(label)), None)
        if at is None:
            name = part.split(":", 1)[0][:40] + (":" if ":" in part else "")
            what = f"unknown why field '{name}'" if name else "an empty part between ' | ' separators"
            errors.append(f"{what}: a why line holds {WHY_LABELS}, in that order, separated by ' | '")
            continue
        label, key, _ = WHY_FIELDS[at]
        if key in fields:
            errors.append(f"'{label}' appears twice in the why line: keep one")
            continue
        if at < last:
            errors.append(f"'{label}' comes after '{WHY_FIELDS[last][0]}': write the why line's fields "
                          f"in the order {WHY_LABELS}")
        last = max(last, at)
        value = fields[key] = part[len(label):].strip()
        if not value or value.lower() == "none":
            fix = "remove the field" if not WHY_FIELDS[at][2] else "write what it records"
            state = "empty" if not value else f"'{value}'"
            errors.append(f"the why line's '{label}' field is {state}: {fix}")
    for label, key, required in WHY_FIELDS:
        if required and key not in fields:
            errors.append(f"the why line has no '{label}' field: add it, keeping the order {WHY_LABELS}")
    hypothesis = fields.get("hypothesis", "")
    if hypothesis and hypothesis.lower() != "none" and " because " not in hypothesis:
        errors.append("the hypothesis has no ' because ': write it as 'hypothesis: <claim> because "
                      "<evidence>'")
    refs = [r.strip() for r in fields["for"].split("; ")] if fields.get("for") else []
    nebulas = []
    if fields.get("for", "").lower() != "none":
        for ref in refs:
            m = next((m for r in REF_RES if (m := r.fullmatch(ref))), None)
            if m:
                nebulas.append(m.group(1))
            else:
                errors.append(f"'{ref}' in the why line's 'for:' field is not a reference: write each as "
                              f"{REF_FORMS}, separated by '; '")
    if errors:
        return None, nebulas, errors
    return ({"hypothesis": fields["hypothesis"], "for": refs, "refuted_if": fields["refuted_if"],
             "ruled_out": fields.get("ruled_out")}, nebulas, [])


def _propagates(text: str) -> bool:
    """Whether the text has one of the PROPAGATION shapes."""
    return any(pattern.search(text) for _, pattern in PROPAGATION)


def parse(text: str) -> tuple[list[dict], list[tuple[int, str, str]]]:
    """Entries {"id", "section", "text", "seen", "line", "why"} and format errors as
    (line, id or "-", message). "why" is None, or for a well-formed why line {"line",
    "hypothesis", "for", "refuted_if", "ruled_out"}. Nebula names are not checked here."""
    entries, errors = _read(text)
    return [{k: e[k] for k in ("id", "section", "text", "seen", "line", "why")} for e in entries], errors


def check(path: str | Path, nebula_names: set[str]) -> list[str]:
    """Every rule the file breaks, as '<path>:<line>: <id or ->: <what to fix>' lines,
    with the path written as given."""
    entries, errors = _read(Path(path).read_text())
    for e in entries:
        for name in e["seen"]:
            if name not in nebula_names:
                errors.append((e["line"], e["id"], f"'{name}' in the seen list is not a nebula of this "
                                                    "repository: use a nebula folder name "
                                                    "(quasar.py list)"))
        for name in dict.fromkeys(e["why_nebulas"]):
            if name not in nebula_names:
                errors.append((e["whys"][0][0], e["id"], f"'{name}' in the why line's 'for:' field is not "
                                                          "a nebula of this repository: use a nebula folder "
                                                          "name (quasar.py list)"))
    errors.sort(key=lambda err: err[0])
    return [f"{path}:{n}: {eid}: {msg}" for n, eid, msg in errors]


def summary(path: Path) -> str:
    """The ok line for a valid file, counting the Lessons and Watching entries that have
    no why line yet."""
    entries, _ = parse(path.read_text())
    line = "ok: " + ", ".join(f"{sum(e['section'] == key for e in entries)} {key}" for key in TITLE_OF)
    missing = sum(e["section"] != "ideas" and e["why"] is None for e in entries)
    if missing:
        line += f"; {missing} {'entry' if missing == 1 else 'entries'} without a why line"
    return line


def show(path: Path, every: bool = False, why: bool = False) -> str:
    """The Lessons entries (and with `every`, the Watching and Ideas entries too) as they
    are in a valid file, for an agent to read; their why lines only with `why`."""
    entries, _ = _read(path.read_text())
    keys = list(TITLE_OF) if every else ["lessons"]
    blocks = []
    for key in keys:
        lines = [HEADING_OF[key]]
        for e in entries:
            if e["section"] == key:
                lines.extend(e["raw"] if why else [e["raw"][0], *e["rest"]])
        if len(lines) == 1:
            lines.append("(none)")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
