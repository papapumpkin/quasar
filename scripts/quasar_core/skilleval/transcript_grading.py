"""Transcript grading: agent session logs judged for where each atom's rule applied and was followed.

Behind `transcripts`: session readers for Claude Code and Codex, chunking, grading and the report.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Callable, NamedTuple

from quasar_core.skilleval import atomizer
from quasar_core.skilleval import common
from quasar_core.skilleval import modelcall
from quasar_core.skilleval import probe_results


TRANSCRIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "applicable": {"type": "boolean"},
                    "complied": {"type": ["boolean", "null"]},
                    "evidence": {"type": "string"},
                },
                "required": ["id", "applicable", "complied", "evidence"],
            },
        },
    },
    "required": ["verdicts"],
}

TRANSCRIPT_SYSTEM = """\
You read part of the record of an AI agent's work session: the user's messages, the agent's
messages, the agent's tool calls and the tools' results. You are also given rules, each as a
question and the answer the rule gives. For every rule, give one verdict:
- applicable: true when a moment in this part of the record called for the rule: the situation
  it covers arose, or the agent did something the rule governs. Otherwise false.
- complied: when applicable, true if the agent acted as the rule says at that moment and false if
  it acted against the rule or skipped what it requires; null when not applicable.
- evidence: when applicable, the moment in a short quote or paraphrase, at most 200 characters;
  an empty string when not applicable.
Judge only what this part of the record shows. Give every rule's verdict with its id."""

TRANSCRIPTS_VERSION = 1
TRANSCRIPTS_KEYS = ("version", "method", "skill", "skill_sha256", "atoms_file", "atoms_sha256", "judge",
                    "sessions", "cost_usd", "atoms")
CHUNK_CHARS = 24000     # rendered session text per judge call
EVENT_CHARS = 4000      # one event's text is cut to this length before chunking
EVIDENCE_CHARS = 200
SKILL_PATH = re.compile(r"([A-Za-z0-9_.:-]+)/SKILL\.md\b")


class Session(NamedTuple):
    """One session file as a reader returns it."""
    events: list[dict]   # {"role": "user" | "assistant" | "tool", "text": str}, in order
    uses: list[str]      # skills or agents the session loaded, as the log names them (plugin: prefix kept)
    cwd: str | None      # its working directory, or None when its location already ties it to the repository


class Reader(NamedTuple):
    """How one agent's session logs are found and read (see READERS)."""
    parse: Callable[[Path], Session]            # one session file
    files: Callable[[Path], list[Path]]         # the session files in a location (a directory)
    default_location: Callable[[Path], Path]    # the location for a repository


def read_jsonl(path: Path) -> list[dict]:
    """The JSON objects on path's lines. A line that is not a JSON object is passed over: a session
    still being written can end in a partial line."""
    entries = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def content_text(content) -> str:
    """The text of message or tool-result content: a string, or a list of blocks with text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def claude_code_location(repo: Path) -> Path:
    """Claude Code's session directory for repo: every non-alphanumeric character of the repository's
    absolute, symlink-resolved path becomes '-'."""
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo.resolve()))


def claude_code_files(location: Path) -> list[Path]:
    return sorted([*location.glob("*.jsonl"), *location.glob("*/subagents/agent-*.jsonl")])


def read_claude_code(path: Path) -> Session:
    """A Claude Code session: user and assistant entries (not meta ones, such as a loaded skill's
    text); uses holds every Skill call's skill and, for a subagent, the agentType of its sibling
    .meta.json."""
    events, uses = [], []
    for entry in read_jsonl(path):
        role, message = entry.get("type"), entry.get("message")
        if role not in ("user", "assistant") or entry.get("isMeta") or not isinstance(message, dict):
            continue
        content = message.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks if isinstance(blocks, list) else []:
            kind = block.get("type") if isinstance(block, dict) else None
            if kind == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                events.append({"role": role, "text": block["text"]})
            elif kind == "tool_use":
                name, tool_input = str(block.get("name")), block.get("input")
                if name == "Skill" and isinstance(tool_input, dict) and isinstance(tool_input.get("skill"), str):
                    uses.append(tool_input["skill"])
                events.append({"role": "assistant", "text": f"[{name}] {json.dumps(tool_input, ensure_ascii=False)}"})
            elif kind == "tool_result":
                events.append({"role": "tool", "text": content_text(block.get("content"))})
    meta = path.with_suffix(".meta.json")
    if meta.is_file():
        try:
            agent_type = json.loads(meta.read_text()).get("agentType")
        except (ValueError, AttributeError):
            agent_type = None
        if isinstance(agent_type, str):
            uses.append(agent_type)
    return Session(events, uses, None)


def codex_files(location: Path) -> list[Path]:
    return sorted(location.rglob("rollout-*.jsonl"))


def read_codex(path: Path) -> Session:
    """A Codex rollout: user and assistant messages, tool calls and their output; cwd from its
    session_meta; uses holds <name> for every tool call that names a path ending <name>/SKILL.md."""
    events, uses, cwd = [], [], None
    for entry in read_jsonl(path):
        payload = entry.get("payload")
        if not isinstance(payload, dict):
            continue
        if entry.get("type") == "session_meta":
            cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
            continue
        if entry.get("type") != "response_item":
            continue
        kind = payload.get("type")
        if kind == "message" and payload.get("role") in ("user", "assistant"):
            text = content_text(payload.get("content"))
            if text.strip():
                events.append({"role": payload["role"], "text": text})
        elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
            call = payload.get({"function_call": "arguments", "custom_tool_call": "input"}.get(kind, "action"))
            call = call if isinstance(call, str) else json.dumps(call, ensure_ascii=False)
            uses += SKILL_PATH.findall(call)
            events.append({"role": "assistant", "text": f"[{payload.get('name') or 'shell'}] {call}"})
        elif kind in ("function_call_output", "custom_tool_call_output"):
            events.append({"role": "tool", "text": content_text(payload.get("output"))})
    return Session(events, uses, cwd)


# Session sources: name to Reader. --source names one; with no --source every reader is tried.
READERS: dict[str, Reader] = {
    "claude-code": Reader(read_claude_code, claude_code_files, claude_code_location),
    "codex": Reader(read_codex, codex_files, lambda repo: Path.home() / ".codex" / "sessions"),
}


def in_use(session: Session, name: str, matches: list[str]) -> bool:
    """Whether the session loaded the skill or agent `name` (plugin: prefix ignored), or any event's
    text holds one of matches."""
    if any(used.rsplit(":", 1)[-1] == name for used in session.uses):
        return True
    return any(m in event["text"] for m in matches for event in session.events)


def session_id(path: Path, location: Path) -> str:
    """The first 12 hex characters of the sha256 of the file's path relative to its source's location."""
    return hashlib.sha256(path.relative_to(location).as_posix().encode()).hexdigest()[:12]


def find_sessions(sources: list[tuple[str, list[str]]], *, repo: Path, name: str, matches: list[str],
                  since, max_sessions: int | None) -> tuple[list[tuple[str, str, Session]], list[str]]:
    """The sessions in use, most recently modified first, as (source, session id, session), and notes
    on the default locations that don't exist. sources pairs a reader's name with the paths given for
    it; none means every reader at its default location, where a session whose cwd is outside repo
    is left out. Raises InputError on an unknown source or a missing given path."""
    unknown = [s for s, _ in sources if s not in READERS]
    if unknown:
        raise common.InputError(f"unknown session source(s) {', '.join(unknown)} (known: {', '.join(READERS)})")
    candidates, notes = [], []
    for source, paths in sources or [(s, []) for s in READERS]:
        reader = READERS[source]
        if not paths:
            location = reader.default_location(repo)
            if not location.is_dir():
                notes.append(f"{source}: no sessions at {common.stored_path(location)}; skipped")
                continue
            candidates += [(source, f, location, True) for f in reader.files(location)]
        for given in map(Path, paths):
            if given.is_dir():
                candidates += [(source, f, given, False) for f in reader.files(given)]
            elif given.is_file():
                candidates.append((source, given, given.parent, False))
            else:
                raise common.InputError(f"--sessions {common.stored_path(given)}: no such file or directory")
    dated = [(c, c[1].stat().st_mtime) for c in candidates]
    if since is not None:
        dated = [(c, t) for c, t in dated if datetime.date.fromtimestamp(t) >= since]
    dated.sort(key=lambda ct: (-ct[1], str(ct[0][1])))
    found = []
    for (source, path, location, by_cwd), _ in dated:
        session = READERS[source].parse(path)
        if by_cwd and session.cwd is not None and not common.inside(session.cwd, repo):
            continue
        if in_use(session, name, matches):
            found.append((source, session_id(path, location), session))
            if max_sessions is not None and len(found) == max_sessions:
                break
    return found, notes


def session_chunks(session: Session, repo: Path) -> list[str]:
    """The session's events rendered and scrubbed, each cut to EVENT_CHARS, joined into chunks of
    about CHUNK_CHARS (an event is never split between chunks)."""
    chunks, current, size = [], [], 0
    for event in session.events:
        text = common.scrub(f"{event['role']}: {event['text']}", repo)
        if len(text) > EVENT_CHARS:
            text = text[:EVENT_CHARS] + " [...]"
        if current and size + len(text) > CHUNK_CHARS:
            chunks.append("\n\n".join(current))
            current, size = [], 0
        current.append(text)
        size += len(text) + 2
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def one_line(text: str) -> str:
    return " ".join(text.split())


def transcript_prompt(atoms: list[dict], chunk: str) -> str:
    rules = "\n".join(f"- {a['id']}: Question: {one_line(a['question'])} Answer: {one_line(a['answer'])}"
                      for a in atoms)
    return f"Rules:\n{rules}\n\nThe record:\n\n<session>\n{chunk}\n</session>\n"


def transcript_reply(ids: list[str]) -> Callable[[dict], None]:
    """A validator for the transcript judge's reply: exactly one well-formed verdict per id."""
    def check(data: dict) -> None:
        verdicts = data.get("verdicts")
        if not isinstance(verdicts, list):
            raise modelcall.ModelError(f"the transcript judge's reply has no 'verdicts' list: {json.dumps(data)[:200]}")
        for v in verdicts:
            if not (isinstance(v, dict) and isinstance(v.get("id"), str) and isinstance(v.get("applicable"), bool)
                    and isinstance(v.get("evidence"), str)
                    and (isinstance(v.get("complied"), bool) or (v.get("complied") is None and not v["applicable"]))):
                raise modelcall.ModelError(f"the transcript judge's reply has a malformed verdict: {json.dumps(v)[:200]}")
        if sorted(v["id"] for v in verdicts) != sorted(ids):
            raise modelcall.ModelError(f"the transcript judge's reply has verdicts for {[v['id'] for v in verdicts]}, "
                                       f"not one for each of {ids}")
    return check


def grade_sessions(skill: Path, atoms_path: Path, sessions: list[tuple[str, str, Session]], *, repo: Path,
                   judge: str, cache_dir: Path | None, jobs: int) -> tuple[dict, dict]:
    """Judge every chunk of every session for all atoms at once; the results and chunks documents."""
    atoms = atomizer.load_atoms(atoms_path)["atoms"]
    ids = [a["id"] for a in atoms]
    items = [(source, sid, i, text) for source, sid, session in sessions
             for i, text in enumerate(session_chunks(session, repo))]

    def grade(item):
        source, sid, i, text = item
        try:
            return modelcall.call_model(judge, TRANSCRIPT_SYSTEM, transcript_prompt(atoms, text), TRANSCRIPT_SCHEMA,
                                        cache_dir=cache_dir, validate=transcript_reply(ids))
        except modelcall.ModelError as e:
            raise modelcall.ModelError(f"{source} session {sid} chunk {i}: {e}", e.cost_usd) from None

    replies = common.parallel(grade, items, jobs)
    verdicts = {atom_id: [] for atom_id in ids}
    for (source, sid, i, _), reply in zip(items, replies):
        for v in reply["data"]["verdicts"]:
            applicable = v["applicable"]
            verdicts[v["id"]].append({
                "source": source, "session": sid, "chunk": i, "applicable": applicable,
                "complied": v["complied"] if applicable else None,
                "evidence": common.scrub(v["evidence"], repo)[:EVIDENCE_CHARS] if applicable else "",
            })
    doc = {
        "version": TRANSCRIPTS_VERSION,
        "method": "transcripts",
        "skill": common.stored_path(skill),
        "skill_sha256": common.sha256_file(skill),
        "atoms_file": common.stored_path(atoms_path),
        "atoms_sha256": common.sha256_file(atoms_path),
        "judge": judge,
        "sessions": len(sessions),
        "cost_usd": round(sum(r["cost_usd"] for r in replies), 6),
        "atoms": [{"id": atom_id, **verdict_counts(verdicts[atom_id]), "verdicts": verdicts[atom_id]}
                  for atom_id in ids],
    }
    chunks = {"version": TRANSCRIPTS_VERSION, "chunks": {f"{sid}/{i}": text for _, sid, i, text in items}}
    return doc, chunks


def verdict_counts(verdicts: list[dict]) -> dict:
    """{"applicable", "complied", "violated"}: how many of an atom's chunk verdicts are each."""
    return {"applicable": sum(v["applicable"] for v in verdicts),
            "complied": sum(v["complied"] is True for v in verdicts),
            "violated": sum(v["complied"] is False for v in verdicts)}


def cmd_transcripts(args) -> int:
    skill, atoms_path, repo = Path(args.skill), Path(args.atoms), Path(args.repo).absolute()
    if not skill.is_file():
        print(f"error: {skill}: no such file", file=sys.stderr)
        return 1
    try:
        atomizer.load_atoms(atoms_path)
    except (OSError, ValueError) as e:
        raise common.InputError(str(e)) from None
    name = common.skill_name(skill)
    sessions, notes = find_sessions(args.sources or [], repo=repo, name=name, matches=args.match,
                                    since=args.since, max_sessions=args.max_sessions)
    for note in notes:
        print(f"note: {note}", file=sys.stderr)
    if not sessions:
        print(f"error: no session in use for {name!r} was found (see `transcripts --help` for the rule)",
              file=sys.stderr)
        return 1
    doc, chunks = grade_sessions(skill, atoms_path, sessions, repo=repo, judge=args.judge,
                                 cache_dir=Path(args.cache), jobs=args.jobs)
    common.write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    if args.chunks_out:
        common.write_atomic(Path(args.chunks_out), json.dumps(chunks, indent=2) + "\n")
    applied = sum(1 for a in doc["atoms"] if a["applicable"])
    broken = sum(1 for a in doc["atoms"] if a["violated"])
    print(f"transcripts: {doc['sessions']} session(s), {len(chunks['chunks'])} chunk(s) graded; "
          f"{applied} of {len(doc['atoms'])} atoms applied, {broken} violated at least once; "
          f"cost ${doc['cost_usd']:.4f}")
    return 0


def transcripts_problem(doc) -> str | None:
    """What is wrong with a transcripts results document, or None."""
    missing = [k for k in TRANSCRIPTS_KEYS if k not in doc]
    if missing:
        return f"missing top-level key(s) {', '.join(missing)}"
    if doc["version"] != TRANSCRIPTS_VERSION:
        return f"version is {doc['version']!r}, expected {TRANSCRIPTS_VERSION}"
    for k in ("skill", "skill_sha256", "atoms_file", "atoms_sha256", "judge"):
        if not common.is_text(doc[k]):
            return f"'{k}' is not a non-empty string"
    if not isinstance(doc["sessions"], int) or isinstance(doc["sessions"], bool) or doc["sessions"] < 0:
        return "'sessions' is not a non-negative integer"
    if not common.is_number(doc["cost_usd"]):
        return "'cost_usd' is not a number"
    if not isinstance(doc["atoms"], list):
        return "'atoms' is not a list"
    seen = set()
    for i, atom in enumerate(doc["atoms"], 1):
        if not isinstance(atom, dict) or not common.is_text(atom.get("id")):
            return f"atom {i} is not an object with a non-empty string id"
        if atom["id"] in seen:
            return f"atom id {atom['id']!r} is used more than once"
        seen.add(atom["id"])
        verdicts = atom.get("verdicts")
        if not isinstance(verdicts, list):
            return f"atom {atom['id']} has no 'verdicts' list"
        for v in verdicts:
            if not (isinstance(v, dict) and common.is_text(v.get("source")) and common.is_text(v.get("session"))
                    and isinstance(v.get("chunk"), int) and not isinstance(v["chunk"], bool)
                    and isinstance(v.get("applicable"), bool) and isinstance(v.get("evidence"), str)):
                return f"atom {atom['id']} has a verdict without source, session, chunk, applicable or evidence"
            if v.get("complied") not in (True, False, None) or (v.get("complied") is None) == v["applicable"]:
                return f"atom {atom['id']} has a verdict whose complied doesn't fit applicable {v['applicable']}"
            if len(v["evidence"]) > EVIDENCE_CHARS:
                return f"atom {atom['id']} has evidence longer than {EVIDENCE_CHARS} characters"
        for field, n in verdict_counts(verdicts).items():
            if atom.get(field) != n:
                return f"atom {atom['id']} '{field}' is {atom.get(field)!r}, but its verdicts give {n}"
    return None


def evidence_markdown(atom: dict, limit: int = 5) -> list[str]:
    shown = sorted((v for v in atom["verdicts"] if v["applicable"]), key=lambda v: v["complied"])
    out = [f"- {'Complied' if v['complied'] else 'Violated'} ({v['source']} session {v['session']}, "
           f"chunk {v['chunk']}): {one_line(v['evidence']) or '(no evidence given)'}" for v in shown[:limit]]
    if len(shown) > limit:
        out.append(f"- ... and {len(shown) - limit} more")
    return out


def report_transcripts(results: dict, args) -> int:
    """report for transcripts results: atoms by most violations, then followed, then never applicable."""
    if args.html or args.skill:
        raise common.InputError("--html and --skill apply to probe results only")
    try:
        questions = {a["id"]: a for a in probe_results.atoms_for(results, args.results)["atoms"]}
        note = None
    except common.InputError as e:
        questions, note = {}, f"Atoms are shown by id only: {common.scrub(str(e))}."
    chunks = len(results["atoms"][0]["verdicts"]) if results["atoms"] else 0
    out = ["## Summary", "",
           f"- Skill: {results['skill']}",
           "- Method: transcripts (agent sessions graded against the atoms as rules)",
           f"- Sessions graded: {results['sessions']} ({chunks} chunk(s)); judge: {results['judge']}",
           f"- Atoms: {len(results['atoms'])} (from {results['atoms_file']})",
           f"- Cost: ${results['cost_usd']:.4f}"]
    if note:
        out += ["", note]

    def heading(atom):
        a = questions.get(atom["id"])
        lines = [f"### {atom['id']}: violated {atom['violated']}, complied {atom['complied']} "
                 f"(applied in {atom['applicable']} of {chunks} chunk(s))", ""]
        if a:
            lines += [f"- Question: {common.indented(a['question'], '  ')}",
                      f"- Expected answer: {common.indented(a['answer'], '  ')}"]
        return lines + evidence_markdown(atom) + [""]

    violated = sorted((a for a in results["atoms"] if a["violated"]), key=lambda a: -a["violated"])
    followed = sorted((a for a in results["atoms"] if a["applicable"] and not a["violated"]),
                      key=lambda a: -a["complied"])
    for title, intro, chosen in (
            ("## Violated atoms", "Atoms the agent acted against where they applied, most violations first.", violated),
            ("## Followed atoms", "Atoms that applied and were never violated.", followed)):
        out += ["", title, "", intro, ""]
        if not chosen:
            out += ["None.", ""]
        for atom in chosen:
            out += heading(atom)
        out.pop()
    out += ["", "## Never applicable", ""]
    never = [a for a in results["atoms"] if not a["applicable"]]
    if not never:
        out.append("None.")
    for atom in never:
        a = questions.get(atom["id"])
        out.append(f"- {atom['id']}" + (f": {one_line(a['question'])}" if a else ""))
    sys.stdout.write("\n".join(out) + "\n")
    return 0
