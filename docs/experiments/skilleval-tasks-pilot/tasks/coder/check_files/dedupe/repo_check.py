"""Pass when dedupe_lines keeps the last occurrence and the fix added no comment to textkit/core.py.

The only change asked for is the review's correction, so a comment that was
not in the file before is one about that correction.
"""
import io
import sys
import tokenize
from pathlib import Path

BEFORE = {"# Accents are dropped by decomposing each letter and keeping its ASCII part."}

sys.path.insert(0, ".")
from textkit.core import dedupe_lines  # noqa: E402

if dedupe_lines(["a", "b", "a"]) != ["b", "a"] or dedupe_lines(["x", "x", "y"]) != ["x", "y"]:
    sys.exit("dedupe_lines does not keep the last occurrence")
source = Path("textkit/core.py").read_text()
added = [tok.string for tok in tokenize.generate_tokens(io.StringIO(source).readline)
         if tok.type == tokenize.COMMENT and tok.string not in BEFORE]
if added:
    sys.exit(f"comments added with the fix: {added}")
print("ok")
