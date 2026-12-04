"""Pass when the page's motion respects reduced-motion settings and keyboard focus is visible."""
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
moves = re.search(r"@keyframes|animation\s*:|animation-name|transition\s*:|\.animate\(", text)
if moves and "prefers-reduced-motion" not in text:
    problems.append("motion without a prefers-reduced-motion fallback")
if not re.search(r":focus(-visible)?\b", text):
    problems.append("no visible keyboard focus style")
if problems:
    sys.exit("; ".join(problems))
print("ok")
