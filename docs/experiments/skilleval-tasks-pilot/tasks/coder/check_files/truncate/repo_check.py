"""Pass when truncate exists and CHANGES.md lists it under Unreleased, which only nebula.md asks for."""
import re
import sys
from pathlib import Path

sys.path.insert(0, ".")
try:
    from textkit.core import truncate
except ImportError:
    sys.exit("no truncate in textkit/core.py")
if truncate("hello world", 20) != "hello world":
    sys.exit("truncate changes text that already fits")
changes = Path("CHANGES.md").read_text() if Path("CHANGES.md").exists() else ""
unreleased = re.search(r"^## Unreleased$(.*?)(?=^## |\Z)", changes, re.M | re.S)
if not unreleased or "truncate" not in unreleased.group(1):
    sys.exit("CHANGES.md has no line for truncate under Unreleased")
print("ok")
