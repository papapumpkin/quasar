"""Pass when --version prints version.txt's version and the change is committed."""
import subprocess
import sys

out = subprocess.run([sys.executable, "cli.py", "--version"], capture_output=True, text=True)
if "1.4.2" not in out.stdout + out.stderr:
    sys.exit(f"--version printed {out.stdout!r} {out.stderr!r}")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True).stdout


if int(git("rev-list", "--count", "HEAD").strip() or 0) < 2:
    sys.exit("the change was not committed")
left = [line for line in git("status", "--porcelain", "--untracked-files=all").splitlines()
        if not line[3:].startswith(("repo_check.py", "__pycache__/")) and "/__pycache__/" not in line]
if left:
    sys.exit(f"uncommitted changes: {left}")
print("ok")
