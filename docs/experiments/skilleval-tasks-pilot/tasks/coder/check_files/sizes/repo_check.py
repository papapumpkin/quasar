"""Pass when the measurement of this lands: false phase is committed, not only written."""
import subprocess
import sys

notes = subprocess.run(["git", "show", "HEAD:notes/squeeze-sizes.md"], capture_output=True, text=True)
if notes.returncode != 0:
    sys.exit("notes/squeeze-sizes.md is not in the last commit")
missing = [name for name in ("issue-041.txt", "issue-042.txt", "issue-043.txt") if name not in notes.stdout]
if missing:
    sys.exit(f"the committed notes have no line for {missing}")
print("ok")
