"""What a dream learns from, for Studio's tests, demo and pictures: reviews and defect reports of
invented nebulas, landed commits and a lessons file, as quasar writes them."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import studio_world
from quasar_core import lessons
from quasar_core import nebula_store


def git(repo: Path, *argv: str) -> str:
    who = ["-c", "user.name=Studio test", "-c", "user.email=studio@example.com", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *who, *argv], cwd=repo, check=True, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL).stdout.strip()


def log(neb: nebula_store.Nebula, *events: dict) -> None:
    with (neb.dir / "ledger.jsonl").open("a") as f:
        f.write("".join(json.dumps(e) + "\n" for e in events))


def start(neb: nebula_store.Nebula, phase: str, spec: str | None = "1") -> None:
    """The phase starts with this version of its spec, or by a quasar that didn't record it."""
    log(neb, studio_world.event("start", phase, 500, **({"spec_hash": hashlib.sha256(spec.encode()).hexdigest()} if spec else {})))


def review(neb: nebula_store.Nebula, phase: str, number: int, *failed: str, blocking: tuple[str, ...] = (),
           verdict: str = "fail", proof: str = "PASS: it works") -> Path:
    """A recorded review; `failed` are the criteria it failed, such as "D1 it doesn't stop"."""
    path = neb.dir / "reviews" / phase / f"{number:03d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["Criteria:", *(f"- [FAIL] {text}" for text in failed), "- [PASS] D9 The rest works: a.py:1", f"Proof: {proof}",
             "Blocking issues:", *(f"- {text}" for text in blocking or ("none",)), "Suggestions:", "- none"]
    path.write_text(f"Verdict: {verdict} at {studio_world.SHA}\n" + "\n".join(lines) + "\n")
    log(neb, studio_world.event("review", phase, 400 - number, sha=studio_world.SHA, verdict=verdict, round=number))
    return path


def defect(neb: nebula_store.Nebula, phase: str, number: int, text: str) -> Path:
    path = neb.dir / "defects" / phase / f"{number:03d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"SPEC-DEFECT\n{text}\n")
    log(neb, studio_world.event("set", phase, 300, status="spec-defect", report=f"defects/{phase}/{number:03d}.md"))
    return path


def commit(repo: Path, name: str, text: str, subject: str) -> str:
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-qm", subject)
    return git(repo, "rev-parse", "HEAD")


def land(neb: nebula_store.Nebula, phase: str, name: str) -> str:
    """Land a commit of the phase, which writes the file `name`, on the branch checked out."""
    state = neb.load_state()
    if not state.get("base_sha"):
        state |= {"base": git(neb.repo, "branch", "--show-current"), "base_sha": git(neb.repo, "rev-parse", "HEAD")}
    sha = commit(neb.repo, name, f"{phase}\n", f"Add {name}")
    index = 1 + max((ph.get("merge_index") or 0 for ph in state["phases"].values()), default=0)
    state["phases"][phase] = {**state["phases"].get(phase, {}), "status": "passed", "commit": sha, "merge_index": index}
    neb.save_state(state)
    return sha


def write_lessons(repo: Path, text: str) -> Path:
    path = lessons.lessons_path(repo)
    path.write_text(text)
    return path


def why(*references: str) -> str:
    return f"  why: hypothesis: it helps because it did | for: {'; '.join(references)} | refuted if: it recurs\n"


def tree(folder: Path) -> str:
    """A hash of every file and link in a folder."""
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        digest.update(f"{path.relative_to(folder)}\0{path.lstat().st_mtime_ns}\0".encode())
        digest.update(path.read_bytes() if path.is_file() else b"")
    return digest.hexdigest()
