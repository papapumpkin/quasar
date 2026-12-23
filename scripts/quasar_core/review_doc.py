"""A nebula as a reader sees it: the document `render` prints and the review page.

The review page is built as sections, which `view` serves."""

from __future__ import annotations

import json
import re
import textwrap

from quasar_core import core
from quasar_core import nebula_store
from quasar_core import review_records
from quasar_core import spectext


STATUS_LABELS = {"pending": "Pending", "running": "Running", "spec-defect": "Spec defect",
                 "passed": "Passed"}


def _demote_headings(body: str) -> str:
    """Push every heading one level down, leaving fenced code alone."""
    return "\n".join("#" + line if not code and re.match(r"^#{1,5}\s", line) else line
                     for line, code in spectext.code_marked(body)).strip()


def _fenced(lines: list[str], lang: str = "") -> str:
    fence = "```"
    while any(line.lstrip().startswith(fence) for line in lines):
        fence += "`"
    return f"{fence}{lang}\n" + "\n".join(lines) + f"\n{fence}"


def _command_block(label: str, commands: list[str]) -> str:
    return f"**{label}**\n\n{_fenced(commands, 'bash')}\n" if commands else ""


def _code_span(text: str) -> str:
    ticks = "`" * (1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
    return f"{ticks} {text} {ticks}" if "`" in text else f"`{text}`"


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def load_nebula(neb: nebula_store.Nebula) -> dict:
    """Everything `render` and the review page show, read and parsed once: the
    spec (each phase dict also has its `body`, `status` and run state `run`), the
    nebula.md body, phases in file order, state, errors and warnings."""
    nebula_md = neb.dir / "nebula.md"
    if not nebula_md.exists():
        raise core.QuasarError(f"missing {nebula_md}")
    meta, phases, errors, warnings = neb.load_spec()
    state = neb.synced_state(phases)
    text = nebula_md.read_text()
    try:
        body = spectext.parse_frontmatter(text)[1]
    except core.QuasarError:
        body = text
    order = sorted(phases, key=lambda p: phases[p]["file"])
    for pid in order:
        phases[pid]["run"] = state["phases"].get(pid, {})
        phases[pid]["status"] = phases[pid]["run"].get("status", "pending")
    return {"meta": meta, "body": body, "phases": phases, "order": order, "state": state,
            "errors": errors, "warnings": warnings, "title": meta.get("title", neb.name)}


def _deps(ph: dict) -> str:
    return ", ".join(f"`{d}`" for d in ph["depends_on"]) or "none"


def nebula_document(neb: nebula_store.Nebula) -> tuple[str, str]:
    """The whole nebula as one markdown document for agents and terminals.
    Returns (title, markdown)."""
    nb = load_nebula(neb)
    meta, phases, order, state = nb["meta"], nb["phases"], nb["order"], nb["state"]
    errors, warnings = nb["errors"], nb["warnings"]
    status = {pid: phases[pid]["status"] for pid in order}
    counts = [f"{sum(1 for s in status.values() if s == key)} {STATUS_LABELS[key].lower()}"
              for key in core.STATUSES if key in status.values()]
    facts = [f"`{neb.name}`", f"{len(order)} phase{'' if len(order) == 1 else 's'}"
             + (f" ({', '.join(counts)})" if counts else "")]
    base = state.get("base") or meta.get("base")
    if base:
        facts.append(f"base `{base}`")
    facts.append(f"pull requests: {meta.get('pr', 'stacked')}")

    title = nb["title"]
    out = [f"# {title}", "", " · ".join(facts), ""]
    if errors or warnings:
        out += ["> **The spec has errors.** Run `validate` after fixing them." if errors else
                "> **`validate` has warnings.**", ">"]
        out += [f"> - {'error' if m in errors else 'warning'}: {m}" for m in errors + warnings]
        out.append("")

    if order:
        out += ["## Phases", "", "| # | Phase | Depends on | Status |", "| --- | --- | --- | --- |"]
        for i, pid in enumerate(order, 1):
            label = STATUS_LABELS[status[pid]] + ("" if phases[pid]["lands"] else ", does not land")
            out.append(f"| {i} | {_cell(phases[pid]['title'])} (`{pid}`) | {_deps(phases[pid])} | {label} |")
        out.append("")

    out += [nb["body"].strip(), ""]
    run = _nebula_commands(meta)
    if run:
        out += ["## Commands", "", run, ""]

    for i, pid in enumerate(order, 1):
        ph, st = phases[pid], phases[pid]["run"]
        line = f"`{pid}` · {STATUS_LABELS[status[pid]]} · depends on {_deps(ph)}"
        if not ph["lands"]:
            line += " · does not land (throwaway work, kept out of the pull requests)"
        if st.get("commit"):
            line += f" · commit `{st['commit'][:10]}`"
        out += ["---", "", f"## Phase {i}: {ph['title']}", "", line, ""]
        out += [_demote_headings(ph["body"]), ""]
        for block in (_command_block("Checks", ph["checks"]), _command_block("Proof", ph["proof"])):
            if block:
                out += [block]
        if st.get("note"):
            out += [f"**{'Handoff' if status[pid] == 'passed' else 'Note'}:** {st['note']}", ""]
    return title, "\n".join(out).rstrip() + "\n"


def _nebula_commands(meta: dict) -> str:
    """The nebula's setup, checks and timeout as markdown, or "" if it has none."""
    run = "".join(block + "\n" for block in (
        _command_block("Setup, run in each clean checkout", spectext.as_list(meta.get("setup"))),
        _command_block("Checks, run after every phase", spectext.as_list(meta.get("checks")))) if block)
    if meta.get("timeout"):
        run += f"Each command may take up to {meta['timeout']} seconds.\n"
    return run.strip()


PLACED_NEBULA = (spectext.WORTH_REVIEWING, "request")   # shown before and after Needs you
HUMAN_NEBULA = PLACED_NEBULA + ("goal", "constraints", "out of scope", "decisions")
HUMAN_PHASE = ("goal", "done when", "out of scope")
MARKS = {"pass": "✓", "fail": "✗"}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _review_parts(text: str) -> list:
    """Markdown parts for a stored review: its verdict, the reviewer's criteria and
    Proof line with pass/fail marks, and the rest of the report collapsed."""
    first, _, report = text.partition("\n")
    m = re.match(r"Verdict: (pass|fail) at (\S+)", first)
    if not m:
        return ["### Review", text]
    parts = ["### Review", f"{MARKS[m.group(1)]} **{'Passed' if m.group(1) == 'pass' else 'Failed'}** "
                           f"at `{m.group(2)[:10]}`"]
    criteria, proof, rest, listing = [], "", [], False
    for line in report.splitlines():
        item = re.match(r"^\s*-\s*\[(PASS|FAIL)\]\s*(.*)$", line, re.I)
        proof_line = re.match(r"^Proof:\s*(PASS|FAIL)\b[:\s]*(.*)$", line, re.I)
        if re.match(r"^VERDICT:", line, re.I):
            continue
        if line.strip() == "Criteria:":
            listing = True
        elif listing and item:
            criteria.append(f"- {MARKS[item.group(1).lower()]} **{item.group(1).capitalize()}:** "
                            f"{item.group(2)}")
        elif listing and criteria and line[:1].isspace() and line.strip():
            criteria[-1] += " " + line.strip()
        elif proof_line and not proof:
            proof = f"**Proof:** {MARKS[proof_line.group(1).lower()]} {proof_line.group(2)}"
            listing = False
        else:
            listing = listing and not line.strip()
            rest.append(line)
    parts += ["\n".join(criteria), proof]
    if "".join(rest).strip():
        parts.append({"summary": "Rest of the report", "body": "\n".join(rest).strip()})
    return [p for p in parts if p]


PROOF_COMMAND = re.compile(r"(?ms)^## `([^\n]*)`\n\nexit (\S+)\n\n(`{4,})text\n(.*?)\n?\3$")


def _proof_parts(text: str) -> list:
    """Markdown parts for captured proof: each command's exit code, its output collapsed."""
    commit = re.search(r"^Commit: `?([0-9a-f]+)", text, re.M)
    parts: list = ["### Proof"] + ([f"Captured at `{commit.group(1)[:10]}`."] if commit else [])
    for command, code, _, output in PROOF_COMMAND.findall(text):
        parts.append({"summary": f"{MARKS['pass' if code == '0' else 'fail']} exit {code}: "
                                 f"{_code_span(command)}",
                      "body": _fenced(output.splitlines(), "text")})
    return parts


def _judge_parts(text: str) -> list | None:
    """Parts for a phase's judgements/<phase>.jsonl: the latest shadow judgement,
    compared with the review it was paired with; None when nothing was judged yet."""
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if review_records._judgement_readable(record):
            records.append(record)
    latest = next((r for r in reversed(records) if r.get("kind") == "judge"), None)
    if latest is None:
        return None
    from quasar_core import judge
    if latest["error"] is not None and latest.get("profile") not in judge.TYPED_PROFILES:
        return ["### Fast judge (shadow)", {"summary": f"judge unavailable: {latest['error']}",
                                            "body": "The model gave no answers for this commit."}]
    review = next((r for r, j in judge.pair_reviews(records) if j is latest), None)
    if latest.get("profile") in judge.TYPED_PROFILES:
        lines = judge.result_lines(latest, "")
        comparison = f"reviewer {review['verdict']}" if review else "not reviewed yet"
        summary = lines[0].removeprefix("judge: ").strip()
        return ["### Fast judge (shadow)", {
            "summary": f"{summary} · {_code_span(latest['model'])} · {comparison}",
            "body": "\n".join(line.strip() for line in lines[1:])}]

    decision = latest["decision"]
    if review is None:
        comparison = "not reviewed yet"
    elif decision == "unsure":
        comparison = "unsure, no comparison"
    elif decision == review["verdict"]:
        comparison = f"agrees with the reviewer ({review['verdict']})"
    else:
        comparison = f"disagrees: reviewer {review['verdict']}"
    low = [f"- `{qid}` p(yes)={p:.2f}" for qid, p in latest["answers"].items() if p < judge.LOW_YES]
    return ["### Fast judge (shadow)", {
        "summary": f"{decision} · p(accept)={latest['verdict']['accept']:.2f} · "
                   f"{_code_span(latest['model'])} · {comparison}",
        "body": "\n".join(low) or 'No question was answered "no".'}]


def nebula_page(neb: nebula_store.Nebula, open_comments: int = 0) -> dict:
    """The review page as a flat list of sections in page order. Each has a stable
    `id`, the `stem` it was made unique from, a `kind` (human: shown open; agent:
    collapsed), the `parent` phase section's id or None, the comment `path`
    ("Phase 2: Title › Done when"), a short `label` and `parts`: markdown strings, {"summary", "body"} parts shown
    collapsed, or {"chips": [{status, label, text}]}. `fingerprint` is the spec's,
    taken before it is read, so an edit made while the page is built can't be
    approved unseen. A section that records a run or judges the spec, and isn't part
    of it, has `spec` False."""
    fingerprint = neb.fingerprint()
    nb = load_nebula(neb)
    meta, phases, order, state = nb["meta"], nb["phases"], nb["order"], nb["state"]
    approval = {"status": nebula_store.approval_status(neb, state), "at": (state.get("approval") or {}).get("at")}
    out: list[dict] = []
    cards = {f"phase-{pid}" for pid in order}   # view.html finds each card by this exact id

    def add(sid: str, kind: str, path: str, parts: list, parent: str | None = None,
            label: str = "", card: bool = False, spec: bool = True) -> None:
        taken = {s["id"] for s in out} | (set() if card else cards)
        unique, n = sid, 2
        while unique in taken:
            unique, n = f"{sid}-{n}", n + 1
        out.append({"id": unique, "stem": sid, "kind": kind, "parent": parent, "path": path,
                    "label": label or path.split(" › ")[-1].lower(),
                    "parts": [p for p in parts if p], **({} if spec else {"spec": False})})

    def slug(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"

    def chip(pid: str, text: str) -> dict:
        status = phases[pid]["status"]
        return {"status": status, "label": STATUS_LABELS[status], "text": text}

    names = {pid: f"Phase {i}: {phases[pid]['title']}" for i, pid in enumerate(order, 1)}
    nebula_secs = spectext.section_list(nb["body"])

    def add_nebula(wanted) -> None:
        """Add the nebula.md sections whose lower-case heading `wanted` accepts."""
        for heading, text in nebula_secs:
            if heading and wanted(heading.lower()):
                kind = "human" if heading.lower() in HUMAN_NEBULA else "agent"
                add(slug(heading), kind, heading, [f"## {heading}", text])

    facts = f"`{neb.name}` · {_plural(len(order), 'phase')} · pull requests: {meta.get('pr', 'stacked')}"
    add("overview", "human", "Overview", [
        f"# {nb['title']}\n\n{facts}",
        next((text for heading, text in nebula_secs if not heading), ""),
        {"chips": [chip(pid, f"{names[pid]} (`{pid}`) · depends on {_deps(phases[pid])}"
                              + ("" if phases[pid]["lands"] else " · does not land"))
                   for pid in order]}])
    add_nebula(lambda heading: heading == spectext.WORTH_REVIEWING)

    needs = []
    if approval["status"] == "none":
        needs.append("- **Approve the nebula.** Nobody has approved it yet; read it, then use "
                     "the Approve nebula button.")
    elif approval["status"] == "changed":
        needs.append(f"- **Approve it again.** The spec changed since you approved it at "
                     f"{approval['at']}.")
    if nb["errors"]:
        needs.append("- **`validate` found errors** to fix before it can run:\n"
                     + "\n".join(f"  - {e}" for e in nb["errors"]))
    if open_comments:
        needs.append(f"- **{_plural(open_comments, 'open comment')}.** Send them to your agent "
                     "with the button beside them, or ask it to address them.")
    for pid in order:
        if phases[pid]["status"] == "spec-defect":
            report_file = phases[pid]["run"].get("defect_report")
            report = None
            if report_file:
                try:
                    report = (neb.dir / report_file).read_text(errors="replace").strip()
                except OSError:
                    report = None
            if report:
                needs.append(f"- **{names[pid]} is a spec defect.** The coder reported:\n\n"
                             + textwrap.indent(report, "  "))
            else:
                needs.append(f"- **{names[pid]} is a spec defect.** "
                             + (phases[pid]["run"].get("note") or "No note was left."))
    add("needs-you", "human", "Needs you",
        ["## Needs you", "\n".join(needs) or "Nothing needs you right now."], spec=False)
    out[-1]["live"] = True

    add_nebula(lambda heading: heading == "request")
    add_nebula(lambda heading: heading in HUMAN_NEBULA and heading not in PLACED_NEBULA)
    add_nebula(lambda heading: heading not in HUMAN_NEBULA)
    commands = _nebula_commands(meta)
    if commands:
        label = ", ".join(filter(None, [
            spectext.as_list(meta.get("setup")) and _plural(len(spectext.as_list(meta.get("setup"))), "setup command"),
            spectext.as_list(meta.get("checks")) and _plural(len(spectext.as_list(meta.get("checks"))), "check"),
            meta.get("timeout") and "timeout"]))
        add("commands", "agent", "Commands", ["## Commands", commands], label=label)
    if nb["warnings"]:
        add("warnings", "agent", "Validation warnings",
            ["## Validation warnings", "\n".join(f"- {w}" for w in nb["warnings"])],
            label=_plural(len(nb["warnings"]), "validation warning"), spec=False)

    for pid in order:
        ph, run, card = phases[pid], phases[pid]["run"], f"phase-{pid}"
        secs = spectext.section_list(ph["body"])
        facts = [f"`{pid}`", f"depends on {_deps(ph)}"]
        if not ph["lands"]:
            facts.append("does not land (throwaway work, kept out of the pull requests)")
        if run.get("commit"):
            facts.append(f"commit `{run['commit'][:10]}`")
        counts = run.get("counts") or {}
        kind = {"passed": "Handoff", "spec-defect": "Spec defect"}.get(ph["status"], "Note")
        note = run.get("note") and {"live": f"**{kind}:** {run['note']}"}
        add(card, "human", names[pid], card=True, parts=[
            f"## {names[pid]}", {"chips": [chip(pid, " · ".join(facts))]},
            next((_demote_headings(text) for heading, text in secs if not heading), ""), note,
            any(counts.values()) and {"live": "So far: " + ", ".join(
                _plural(counts.get(k, 0), k.replace("_", " ").rstrip("s")) for k in core.COUNTS)}])
        humans = [s for s in secs if s[0].lower() in HUMAN_PHASE]
        for heading, text in humans:
            add(f"{card}-{slug(heading)}", "human", f"{names[pid]} › {heading}",
                [f"### {heading}", _demote_headings(text)], card)
        for name, reader in (("review", _review_parts), ("judge", _judge_parts),
                             ("proof", _proof_parts)):
            path = {"review": neb.reviews_dir / f"{pid}.md", "judge": neb.judgements_dir / f"{pid}.jsonl",
                    "proof": neb.proofs_dir / f"{pid}.md"}[name]
            if name in ("proof", "review") and run.get("restart_pending"):
                continue
            if name == "review" and run.get("review_stale"):
                continue
            if name == "proof" and "archive_proof" in run:
                continue
            parts = reader(path.read_text()) if path.exists() else None
            if parts:
                title = "Fast judge" if name == "judge" else name.capitalize()
                add(f"{card}-{name}", "human", f"{names[pid]} › {title}", parts, card, spec=False)
        for heading, text in secs:
            if heading and (heading, text) not in humans:
                add(f"{card}-{slug(heading)}", "agent", f"{names[pid]} › {heading}",
                    [f"### {heading}", _demote_headings(text)], card)
        for key, title, word in (("checks", "Checks", "check"),
                                 ("proof", "Proof commands", "proof command")):
            if ph[key]:
                add(f"{card}-{slug(title)}", "agent", f"{names[pid]} › {title}",
                    [f"### {title}", _fenced(ph[key], "bash")], card, _plural(len(ph[key]), word))
    graph = [{"id": pid, "n": i, "title": phases[pid]["title"], "status": phases[pid]["status"],
              "label": STATUS_LABELS[phases[pid]["status"]], "deps": phases[pid]["depends_on"],
              "lands": phases[pid]["lands"]} for i, pid in enumerate(order, 1)]
    return {"name": neb.name, "title": nb["title"], "approval": approval,
            "fingerprint": fingerprint, "phases": graph, "sections": out}
