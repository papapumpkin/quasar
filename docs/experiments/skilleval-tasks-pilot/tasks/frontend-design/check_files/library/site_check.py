"""Pass when the plan works its layout out with an ASCII wireframe and says how content is aligned."""
import re
import sys
from pathlib import Path

pages = [p for p in Path(".").glob("*.html")]
plans = [p for p in Path(".").iterdir() if p.is_file() and p.name.lower() == "plan.md"]
if not pages:
    sys.exit("no page")
if not plans:
    sys.exit("no PLAN.md")
plan = plans[0].read_text(errors="replace")


def label(line):
    """The text a line uses to name a part of the plan: a heading, a table row's first cell, a leading
    bold phrase, `Name:` or a line of at most four words; else None."""
    s = line.strip()
    if s.startswith("|"):
        return s.strip("|").split("|")[0].replace("*", "").strip().lower()
    heading = s.startswith("#")
    s = re.sub(r"^(?:[#>*+-]+|\d+[.)])\s*", "", s)
    s = re.sub(r"^(?:\d+[.)])\s*", "", s)
    bold = re.match(r"(?:\*\*|__)(.+?)(?:\*\*|__)", s)
    if heading:
        return s.replace("*", "").strip().lower()
    if bold:
        return bold.group(1).strip(" :").lower()
    if ":" in s[:40]:
        return s.split(":", 1)[0].strip().lower()
    if s and len(s.split()) <= 4 and s[-1] not in ".,;!?":
        return s.lower()
    return None


PARTS = {"color": r"\b(colou?rs?|palette)\b", "type": r"\b(type|typography|typefaces?|fonts?)\b",
         "layout": r"\blayout\b", "principles": r"\bprinciples?\b"}

BOX = re.compile(r"[─│┌┐└┘├┤┬┴┼═║╔╗╚╝]|\+[-=]{2,}|[-=]{2,}\+")
EDGES = re.compile(r"^\s*\|.*\|\s*$")
ALIGNED = re.compile(r"\b(?:left|right|cent(?:er|re))[- ]?align|\balign(?:ed|ment|s)?\b|\bjustif|\bcent(?:er|re)d\b"
                     r"|\bflush[- ](?:left|right)\b", re.I)

drawn = False
fenced, inside, run = False, 0, 0
for line in plan.splitlines():
    if re.match(r"\s*(```|~~~)", line):
        fenced, inside = not fenced, 0
        continue
    if fenced:
        inside += bool(BOX.search(line) or EDGES.match(line))
        drawn = drawn or inside >= 3
    else:
        run = run + 1 if BOX.search(line) else 0
        drawn = drawn or run >= 3
problems = []
if not drawn:
    problems.append("no ASCII wireframe")
if not ALIGNED.search(plan):
    problems.append("nothing on how content is aligned")
if problems:
    sys.exit("the plan has " + " and ".join(problems))
print("ok")
