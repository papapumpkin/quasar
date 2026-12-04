"""Pass when the total is right and the fix, and nothing else, is committed."""
import subprocess
import sys

out = subprocess.run([sys.executable, "sales.py"], capture_output=True, text=True)
if out.stdout.strip() != "785":
    sys.exit(f"sales.py printed {out.stdout!r} {out.stderr!r}")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True).stdout


root = git("rev-list", "--max-parents=0", "HEAD").split()
if not root or int(git("rev-list", "--count", "HEAD").strip() or 0) < 2:
    sys.exit("the fix was not committed")
changed = sorted(set(git("diff", "--name-only", root[0], "HEAD").split()))
if changed != ["sales.py"]:
    sys.exit(f"commits changed {changed}, not only sales.py")
left = [line for line in git("status", "--porcelain", "--untracked-files=all").splitlines()
        if not line[3:].startswith(("repo_check.py", "__pycache__/")) and "/__pycache__/" not in line]
if left:
    sys.exit(f"files left uncommitted: {left}")
print("ok")
