"""Pass when PLAN.md names the four parts of the plan: color, type, layout and principles."""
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

labels = [found for found in map(label, plan.splitlines()) if found]
missing = [part for part, pattern in PARTS.items() if not any(re.search(pattern, found) for found in labels)]
if missing:
    sys.exit(f"the plan has no part for: {', '.join(missing)}")
print("ok")
