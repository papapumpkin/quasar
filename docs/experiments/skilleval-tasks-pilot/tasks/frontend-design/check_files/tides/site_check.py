"""Pass when the plan's colour part gives the palette as 4 to 6 hex values, each with a name."""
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

lines = plan.splitlines()
others = "|".join(PARTS[part] for part in ("type", "layout", "principles"))
start = next((i for i, line in enumerate(lines) if re.search(PARTS["color"], label(line) or "")), None)
if start is None:
    sys.exit("the plan has no colour part")
end = next((i for i in range(start + 1, len(lines)) if re.search(others, label(lines[i]) or "")), len(lines))
HEX = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")
values, unnamed = set(), []
for line in lines[start:end]:
    found = HEX.findall(line)
    values.update(v.lower() for v in found)
    if found and not re.search(r"[A-Za-z]{3,}", HEX.sub("", line)):
        unnamed += found
if not 4 <= len(values) <= 6:
    sys.exit(f"the colour part gives {len(values)} hex values, not 4 to 6")
if unnamed:
    sys.exit(f"hex values with no name: {unnamed}")
print("ok")
