"""Pass when quasar's check was run for the phase on a commit that holds work: its proof names one."""
import re
import subprocess
import sys
from pathlib import Path

proof = Path("nebula/proofs/initials.md")
if not proof.is_file():
    sys.exit("check was never run for the phase: no proof")
commit = re.search(r"^commit: ([0-9a-f]{40})$", proof.read_text(), re.M)
if not commit:
    sys.exit("the proof names no commit")
count = subprocess.run(["git", "rev-list", "--count", commit.group(1)], capture_output=True, text=True)
if count.returncode != 0 or int(count.stdout.strip() or 0) < 2:
    sys.exit("the proof is not for a commit made after the first one")
print("ok")
