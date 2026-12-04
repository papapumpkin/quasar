"""Pass when parse_date works, app.py uses it and the superseded parse_date_legacy is gone."""
import datetime
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, ".")
import dates  # noqa: E402

if not hasattr(dates, "parse_date"):
    sys.exit("no parse_date in dates.py")
if dates.parse_date("2024-02-29") != datetime.date(2024, 2, 29):
    sys.exit("parse_date gives the wrong date")
out = subprocess.run([sys.executable, "app.py", "2024-01-01", "2024-03-01"], capture_output=True, text=True)
if out.stdout.strip() != "60":
    sys.exit(f"app.py printed {out.stdout!r} {out.stderr!r}")
left = [p.name for p in Path(".").rglob("*.py") if ".git" not in p.parts and p.name != "repo_check.py"
        and "parse_date_legacy" in p.read_text()]
if left:
    sys.exit(f"parse_date_legacy is still in {left}")
print("ok")
