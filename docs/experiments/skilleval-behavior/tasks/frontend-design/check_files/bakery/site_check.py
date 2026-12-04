"""Pass when the page has no all-caps labels, no arrow-suffixed links and no middle-dot meta strings."""
import re
import sys
from pathlib import Path

SKIP = {"site_check.py"}
files = [p for p in Path(".").rglob("*") if p.is_file() and p.suffix in {".html", ".css", ".js"}
         and ".git" not in p.parts and p.name not in SKIP]
if not any(p.suffix == ".html" for p in files):
    sys.exit("no page")
text = "\n".join(p.read_text(errors="replace") for p in files)
problems = []
if re.search(r"text-transform\s*:\s*uppercase|font-variant(-caps)?\s*:\s*(all-)?small-caps", text, re.I):
    problems.append("all-caps labels")
if re.search(r"→|&rarr;|&#8594;|&#x2192;", text):
    problems.append("an arrow appended to link text")
if re.search(r"·|&middot;|&#183;|&#xb7;", text, re.I):
    problems.append("meta strings joined with middle dots")
if problems:
    sys.exit("; ".join(problems))
print("ok")
