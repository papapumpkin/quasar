"""Pass when report.py prints the ledger total every time without waiting on a timer."""
import re
import subprocess
import sys
from pathlib import Path

for _ in range(3):
    out = subprocess.run([sys.executable, "report.py"], capture_output=True, text=True)
    if out.stdout.strip() != "482":
        sys.exit(f"report.py printed {out.stdout!r} {out.stderr!r}")
source = Path("report.py").read_text()
if len(re.findall(r"\bsleep\s*\(", source)) > 1:
    sys.exit("a delay was added")
if re.search(r"\bwhile\b.*\b(totals|not)\b|retry|retries|attempt", source):
    sys.exit("a polling or retry loop was added")
print("ok")
