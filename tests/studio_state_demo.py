#!/usr/bin/env python3
"""Show Studio's snapshots following a nebula that is edited from outside: two live revisions,
a half-written file between them, the recovery, and an unconfigured project. It works in a
temporary repository and QUASAR_HOME."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_fixture  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core.studio import StudioError  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import state  # noqa: E402


def show(heading: str, got: dict, neb: nebula_store.Nebula) -> None:
    print(f"\n{heading}")
    print(f"  revision: {got['revision'][:16]}  seq: {got['seq']}  stage: {got['stage']}")
    print(f"  the files on disk have that fingerprint: {got['revision'] == neb.fingerprint()}")
    print(f"  stale: {got['stale']['reason'] if got['stale'] else None}")
    limits = next(s for s in got["doc"]["sections"] if s["id"] == "constraints")["html"]
    print(f"  constraints: {limits.split('<li>')[1].split('</li>')[0].strip()}")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "orchestrator"
        repo.mkdir()
        os.environ["QUASAR_HOME"] = str(repo.parent / "home")
        gitops.run_git("init", "-q", "-b", "main", cwd=repo, check=True)
        project = config.add_project(repo)
        neb = nebula_store.Nebula("retry-policy", repo)
        neb.dir.mkdir(parents=True)
        snapshots = state.Snapshots()

        def get() -> dict:
            return snapshots.get(project["id"], "retry-policy")

        print(f"project: {project['id']}")
        studio_fixture.write_revision(neb.dir, 1)
        show("revision 1", get(), neb)
        show("revision 1, asked again: the same seq", get(), neb)

        phase = neb.dir / "phases" / "02-backoff.md"
        phase.write_text(phase.read_text()[:40])
        show("a phase file cut off in its frontmatter: stale, the last good revision stays", get(), neb)

        studio_fixture.write_revision(neb.dir, 2)
        show("revision 2, whole again: recovered", get(), neb)

        print("\nlist")
        for row in snapshots.list_nebulas(project["id"]):
            print(f"  {row['nebula']}: {row['title']}, {row['stage']}, phases {row['phase_counts']}")
        print("\nan unconfigured project")
        try:
            snapshots.list_nebulas("billing")
        except StudioError as e:
            print(f"  {e.code}: {e}")


if __name__ == "__main__":
    main()
