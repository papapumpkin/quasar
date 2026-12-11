"""Probe reports: outcomes per atom and per line of the skill, as Markdown or HTML, behind `report`."""

from __future__ import annotations

import html
import sys
from pathlib import Path

from quasar_core.skilleval import common
from quasar_core.skilleval import probe_results
from quasar_core.skilleval import pvalues


MARKERS = {"harmful": "H", "ineffective": "I", "nonspecific": "S", "novel": "N", "redundant": "R", None: "·"}
# What a probe asked and what it was judged against, by method.
ASKED_LABELS = {"question": ("Question", "Expected answer"), "scenario": ("Situation", "Required action")}


def line_outcomes(atoms: list[dict], strict: dict, line_count: int) -> list[str | None]:
    """The strict outcome of each line (index 0 is line 1), the most urgent covering atom winning.

    None marks a line no atom covers.
    """
    lines: list[str | None] = [None] * line_count
    for atom in atoms:
        o = strict[atom["id"]]
        first, last = atom["lines"]
        for i in range(first - 1, min(last, line_count)):
            if lines[i] is None or probe_results.URGENCY.index(o) < probe_results.URGENCY.index(lines[i]):
                lines[i] = o
    return lines


def annotated_lines(atoms_doc: dict, skill: Path, strict: dict) -> tuple[list[str], list[str | None]] | str:
    """The skill's lines and their outcomes, or a sentence saying why the per-line view is skipped."""
    if not skill.is_file():
        return f"The per-line view is skipped: {skill} does not exist."
    if common.sha256_file(skill) != atoms_doc["skill_sha256"]:
        return (f"The per-line view is skipped: {skill} has changed since atomizing "
                "(its hash differs from the atoms file's skill_sha256), so the atoms' line numbers "
                "no longer apply.")
    text = skill.read_text().splitlines()
    return text, line_outcomes([a for a in atoms_doc["atoms"] if a["id"] in strict], strict, len(text))


def arm_markdown(label: str, arm: dict) -> list[str]:
    out = [f"- {label}:"]
    for i, (answer, ok) in enumerate(zip(arm["answers"], arm["strict"]), 1):
        out.append(f"  {i}. strict {'pass' if ok else 'fail'}: {common.indented(answer, '     ')}")
    return out


def asked_markdown(item: dict, method: str) -> list[str]:
    asked, expected = ASKED_LABELS[method]
    return [f"- {asked}: {common.indented(item['asked'], '  ')}",
            f"- {expected}: {common.indented(item['expected'], '  ')}"]


def atom_markdown(item: dict, result_atom: dict, method: str) -> list[str]:
    o = probe_results.atom_outcomes(result_atom)
    first, last = item["lines"]
    span = f"line {first}" if first == last else f"lines {first}-{last}"
    return [
        f"### {item['id']} ({item['kind']}, {span})",
        "",
        f"- Outcome: lenient {o['lenient']}, strict {o['strict']}",
        *asked_markdown(item, method),
        *arm_markdown("Without the skill", result_atom["without"]),
        *arm_markdown("With the skill", result_atom["with"]),
        *(arm_markdown("With the placebo", result_atom["placebo"]) if "placebo" in result_atom else []),
        "",
    ]


def fence_for(lines: list[str]) -> str:
    """A code fence longer than any run of backticks in lines."""
    ticks = 3
    for line in lines:
        run = 0
        for ch in line:
            run = run + 1 if ch == "`" else 0
            ticks = max(ticks, run + 1)
    return "`" * ticks


def method_summary(results: dict) -> str:
    """The method line of a probe report: how atoms were asked and whether a context padded them."""
    if results["method"] == "scenario":
        asked = f"scenario (situations from {results['scenarios_file']})"
    else:
        asked = "question"
    padded = "a context file before the system prompt" if results["context_sha256"] else "no context file"
    placebo = f"; placebo {results['placebo_file']}" if probe_results.has_placebo(results) else ""
    return f"{asked}; {padded}{placebo}"


def report_markdown(results: dict, atoms_doc: dict, items: dict, view, significance: list[str]) -> str:
    outcomes = {a["id"]: probe_results.atom_outcomes(a) for a in results["atoms"]}
    counts = probe_results.outcome_counts(results)
    out = ["## Summary", "", f"- Skill probed: {results['skill']}"]
    if atoms_doc["skill"] != results["skill"]:
        out.append(f"- Skill atomized: {atoms_doc['skill']}")
    out += [
        f"- Method: {method_summary(results)}",
        f"- Atoms: {len(results['atoms'])} (from {results['atoms_file']})",
        f"- Answerer: {results['answerer']}; judge: {results['judge']}; samples per arm: {results['samples']}",
        f"- Cost: ${results['cost_usd']:.4f}",
        f"- Words: {results['skill_words']}",
        "",
        "## Outcome counts",
        "",
        "| outcome | lenient | strict |",
        "| --- | ---: | ---: |",
    ]
    out += [f"| {o} | {counts['lenient'][o]} | {counts['strict'][o]} |" for o in probe_results.outcomes_of(results)]
    out += ["", "## Significance", "", *(f"- {line}" for line in significance)]
    harmful = [a for a in results["atoms"] if "harmful" in outcomes[a["id"]].values()]

    def strict_only(o: str) -> list[dict]:
        return [a for a in results["atoms"] if outcomes[a["id"]]["strict"] == o and a not in harmful]
    sections = [("## Harmful atoms", harmful), ("## Ineffective atoms", strict_only("ineffective"))]
    if probe_results.has_placebo(results):
        sections.append(("## Nonspecific atoms", strict_only("nonspecific")))
    for heading, chosen in sections:
        out += ["", heading, ""]
        if not chosen:
            out.append("None.")
        for a in chosen:
            out += atom_markdown(items[a["id"]], a, results["method"])
        if chosen:
            out.pop()
    out += ["", "## Per-line view", ""]
    if isinstance(view, str):
        out.append(view)
    else:
        text, line_os = view
        out.append("Markers by strict outcome: "
                   + ", ".join(f"{MARKERS[o]} {o}" for o in probe_results.urgency_of(results))
                   + f", {MARKERS[None]} uncovered.")
        out.append("")
        width = len(str(len(text)))
        body = [f"{n:>{width}} {MARKERS[o]} {line}".rstrip() for n, (line, o) in enumerate(zip(text, line_os), 1)]
        fence = fence_for(body)
        out += [fence, *body, fence]
    return "\n".join(out) + "\n"


HTML_COLOURS = {"harmful": "#f8c4c4", "ineffective": "#f8e3b0", "nonspecific": "#e2d6f3", "novel": "#c8ecc8",
                "redundant": "#dde3ea", None: "#ffffff"}


def report_html(results: dict, view, significance: list[str]) -> str:
    esc = html.escape
    counts = probe_results.outcome_counts(results)
    shown = (*probe_results.urgency_of(results), None)
    css = "\n".join(
        ["body{font-family:system-ui,sans-serif;margin:2em;color:#222}",
         "table{border-collapse:collapse}td,th{border:1px solid #bbb;padding:.2em .6em;text-align:right}",
         "th:first-child,td:first-child{text-align:left}",
         ".skill{font-family:ui-monospace,monospace;font-size:13px;border:1px solid #bbb}",
         ".l{white-space:pre-wrap;padding:0 .5em}.n{color:#777;display:inline-block;width:4em}",
         ".m{display:inline-block;width:1.5em;font-weight:bold}",
         ".legend span{display:inline-block;padding:.1em .6em;margin-right:.4em;border:1px solid #bbb}"]
        + [f".{o or 'uncovered'}{{background:{c}}}" for o, c in HTML_COLOURS.items() if o in shown])
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f"<title>skilleval report: {esc(results['skill'])}</title>",
        f"<style>\n{css}\n</style></head><body>",
        f"<h1>skilleval report: {esc(results['skill'])}</h1>",
        f"<p>Method: {esc(method_summary(results))}.</p>",
        f"<p>{len(results['atoms'])} atoms; answerer {esc(results['answerer'])}, judge "
        f"{esc(results['judge'])}, {results['samples']} sample(s) per arm; cost "
        f"${results['cost_usd']:.4f}; {results['skill_words']} words.</p>",
        "<h2>Outcome counts</h2>",
        "<table><tr><th>outcome</th><th>lenient</th><th>strict</th></tr>",
    ]
    parts += [f'<tr class="{o}"><td>{o}</td><td>{counts["lenient"][o]}</td><td>{counts["strict"][o]}</td></tr>'
              for o in probe_results.outcomes_of(results)]
    parts += ["</table>", "<h2>Significance</h2>", *(f"<p>{esc(line)}</p>" for line in significance),
              "<h2>Per-line view</h2>"]
    if isinstance(view, str):
        parts.append(f"<p>{esc(view)}</p>")
    else:
        parts.append('<div class="legend">Strict outcome: '
                     + "".join(f'<span class="{o or "uncovered"}">{MARKERS[o]} {o or "uncovered"}</span>'
                               for o in shown)
                     + "</div>")
        parts.append('<div class="skill">')
        text, line_os = view
        for n, (line, o) in enumerate(zip(text, line_os), 1):
            parts.append(f'<div class="l {o or "uncovered"}"><span class="n">{n}</span>'
                         f'<span class="m">{MARKERS[o]}</span><span class="t">{esc(line)}</span></div>')
        parts.append("</div>")
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"


def report_probe(results: dict, args) -> int:
    """report for question and scenario probes."""
    atoms_doc, items = probe_results.asked_items(results, args.results)
    strict = {a["id"]: probe_results.atom_outcomes(a)["strict"] for a in results["atoms"]}
    view = annotated_lines(atoms_doc, Path(args.skill) if args.skill else common.stored_to_path(atoms_doc["skill"]),
                           strict)
    sig = [*pvalues.significance_lines(pvalues.significance(results, pvalues.DEFAULT_ALPHA)),
           f"Full table: skilleval.py stats {common.stored_path(args.results)}"]
    sys.stdout.write(report_markdown(results, atoms_doc, items, view, sig))
    if args.html:
        common.write_atomic(Path(args.html), report_html(results, view, sig))
    return 0


def verdict_vector(mode: str, verdicts: list[bool]) -> str:
    """One mode's verdicts as `<mode> K/N V`, V the verdicts in sample order as T and F."""
    return f"{mode} {sum(1 for v in verdicts if v)}/{len(verdicts)} {''.join('T' if v else 'F' for v in verdicts)}"
