#!/usr/bin/env python3
"""The retry-policy nebula Studio's tests share, in two revisions. Run as a script, it reads
both through quasar's own readers in a temporary repository and QUASAR_HOME, and prints the
versions in use, the fingerprints, the sections that changed and what validation says."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from quasar_core import gitops  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import review_doc  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "studio"
REVISIONS = (1, 2)


def write_revision(neb_dir: Path, revision: int) -> None:
    """Make the nebula folder hold exactly this revision's spec. Its state, comments and
    other files stay."""
    if revision not in REVISIONS:
        raise ValueError(f"no revision {revision}; there are {REVISIONS}")
    source = FIXTURES / "retry-policy" / f"r{revision}"
    phases = neb_dir / "phases"
    phases.mkdir(exist_ok=True)
    wanted = sorted((source / "phases").glob("*.md"))
    for old in set(phases.glob("*.md")) - {phases / path.name for path in wanted}:
        old.unlink()
    for path in wanted:
        shutil.copyfile(path, phases / path.name)
    shutil.copyfile(source / "nebula.md", neb_dir / "nebula.md")


def spec_sections(page: dict) -> dict[str, list]:
    """A page's sections by id with the parts that come from the spec: no live section, and
    no `chips` or `live` part."""
    return {s["id"]: [p for p in s["parts"]
                      if not (isinstance(p, dict) and ("chips" in p or "live" in p))]
            for s in page["sections"] if not s.get("live")}


def section_changes(before: dict, after: dict) -> dict[str, list[str]]:
    """The section ids added, removed and changed between two pages, in page order."""
    old, new = spec_sections(before), spec_sections(after)
    return {"added": [i for i in new if i not in old],
            "removed": [i for i in old if i not in new],
            "changed": [i for i in new if i in old and new[i] != old[i]]}


def rex_version() -> str:
    if not shutil.which("rex"):
        return "not installed"
    run = subprocess.run(["rex", "--autostart=false", "version", "--json"], stdin=subprocess.DEVNULL,
                         capture_output=True, text=True, timeout=20)
    if run.returncode:
        return f"no version (exit {run.returncode})"
    version = json.loads(run.stdout)
    return f"{version['rex_version']}, API revision {version['api_revision']}"


def quasar_version() -> str:
    return json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]


def main() -> None:
    git = gitops.run_git("--version", cwd=ROOT, capture_output=True, text=True, check=True)
    print(f"python: {platform.python_version()}")
    print(f"git: {git.stdout.strip().removeprefix('git version ')}")
    print(f"quasar: {quasar_version()}")
    print(f"rex: {rex_version()}")
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "repo"
        repo.mkdir()
        os.environ["QUASAR_HOME"] = str(repo.parent / "home")
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
        neb = nebula_store.Nebula("retry-policy", repo)
        neb.dir.mkdir(parents=True)
        pages = []
        for revision in REVISIONS:
            write_revision(neb.dir, revision)
            _, phases, errors, warnings = neb.load_spec()
            pages.append(review_doc.nebula_page(neb))
            print(f"\nrevision {revision}")
            print(f"  phases: {', '.join(phases)}")
            print(f"  fingerprint: {neb.fingerprint()}")
            print(f"  validation: {len(errors)} errors, {len(warnings)} warnings")
            for message in errors + warnings:
                print(f"    {message}")
        print("\nsections, revision 1 to revision 2")
        for kind, ids in section_changes(*pages).items():
            print(f"  {kind}: {', '.join(ids) or 'none'}")


if __name__ == "__main__":
    main()
