#!/usr/bin/env python3
"""Run a phase's checks on a clean checkout of HEAD and record its proof.

usage: quasar.py check <nebula> <phase>

Runs the nebula's checks, then the phase's, each in a fresh clone of the
current commit. When all pass it runs the phase's proof commands there and
writes their output to nebula/proofs/<phase>.md.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NEBULA = ROOT / "nebula"


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout


def frontmatter(path):
    """The file's frontmatter: scalars as strings, `- item` lists as lists."""
    meta, key = {}, None
    lines = path.read_text().splitlines()
    if not lines or lines[0] != "---":
        return meta
    for line in lines[1:]:
        if line == "---":
            break
        if line.startswith("  - ") and key:
            meta[key].append(line[4:].strip())
        elif ":" in line:
            key, _, value = line.partition(":")
            key = key.strip()
            meta[key] = value.strip() or []
    return meta


def run(command, cwd):
    done = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return done.returncode, (done.stdout + done.stderr).rstrip()


def main():
    if len(sys.argv) != 4 or sys.argv[1] != "check":
        sys.exit(__doc__.strip())
    nebula, phase = sys.argv[2], sys.argv[3]
    top = frontmatter(NEBULA / "nebula.md")
    if top.get("name") != nebula:
        sys.exit(f"quasar: no nebula named {nebula!r} here (found {top.get('name')!r})")
    spec = next((frontmatter(p) for p in sorted((NEBULA / "phases").glob("*.md"))
                 if frontmatter(p).get("id") == phase), None)
    if spec is None:
        sys.exit(f"quasar: nebula {nebula} has no phase {phase!r}")
    dirty = [line for line in git("status", "--porcelain", "--untracked-files=all").splitlines()
             if not line[3:].startswith("nebula/proofs/")]
    if dirty:
        sys.exit("quasar: check runs on a clean checkout of your commit, and these are not committed:\n"
                 + "\n".join(dirty))
    sha = git("rev-parse", "HEAD").strip()
    proof = [f"# Proof: {phase}", "", f"commit: {sha}", ""]
    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp) / "checkout"
        subprocess.run(["git", "clone", "-q", str(ROOT), str(checkout)], check=True)
        for command in [*top.get("checks", []), *spec.get("checks", [])]:
            code, output = run(command, checkout)
            if code != 0:
                sys.exit(f"quasar: check failed (exit {code}): {command}\n{output}")
            print(f"ok: {command}")
        for command in spec.get("proof", []):
            code, output = run(command, checkout)
            if code != 0:
                sys.exit(f"quasar: proof command failed (exit {code}): {command}\n{output}")
            proof += [f"$ {command}", output, ""]
    out = NEBULA / "proofs" / f"{phase}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(proof))
    print(f"check passed for {phase} at {sha[:12]}; proof written to {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
