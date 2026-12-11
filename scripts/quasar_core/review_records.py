"""Review and defect rounds: round files, reviewers' reports, findings and judgements.

Also when a failed review counts toward the review cap."""

from __future__ import annotations

import errno
import json
import os
import re
import stat
import tempfile
from pathlib import Path

from quasar_core import core
from quasar_core import nebula_store


def spec_changed(previous: dict, current: dict) -> bool:
    """Compare known hashes, honoring a reset recorded using the accepted state."""
    return current.get("review_reset") is True or any(
        previous.get(key) is not None and current.get(key) is not None
        and previous[key] != current[key] for key in ("spec_hash", "nebula_hash"))


def review_checkpoint(start: dict) -> int | None:
    """The failed-review count a legacy start event recorded, or None."""
    checkpoint = start.get("review_count")
    return checkpoint if type(checkpoint) is int and checkpoint >= 0 else None


def resets_review_count(previous: dict, start: dict) -> bool:
    """Whether `failed_reviews` resets or overwrites its count at the start event
    `start`, `previous` being the start before it ({} for none)."""
    return spec_changed(previous, start) or review_checkpoint(start) is not None


def failed_reviews(events: list[dict]) -> int:
    """Replay failed reviews across spec changes and a legacy count checkpoint."""
    fails, previous = 0, {}
    for event in events:
        if event.get("event") == "start":
            if spec_changed(previous, event):
                fails = 0
            checkpoint = review_checkpoint(event)
            if checkpoint is not None:
                fails = checkpoint
            previous = event
        elif event.get("event") == "review" and event.get("verdict") == "fail":
            fails += 1
    return fails


def append_judgement(neb: nebula_store.Nebula, phase: str, record: dict) -> None:
    """Append one line to judgements/<phase>.jsonl. Hold the nebula lock."""
    neb.judgements_dir.mkdir(parents=True, exist_ok=True)
    with open(neb.judgements_dir / f"{phase}.jsonl", "a") as f:
        f.write(json.dumps(record) + "\n")


def read_report(path: str, what: str) -> str:
    """The text of a report file the run wrote. A symlink as the last path component is
    refused (O_NOFOLLOW, so checking and opening are one step): a link planted at the
    report's path must not become the evidence for a verdict."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise core.QuasarError(f"refusing the {what} {path}: it is a symlink; write the report "
                                   "itself to that path")
        raise core.QuasarError(f"cannot read the {what} {path}: {e}")
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise core.QuasarError(f"refusing the {what} {path}: it is not a regular file")
        with open(fd, "rb", closefd=False) as f:
            return f.read().decode()
    except (OSError, UnicodeDecodeError) as e:
        raise core.QuasarError(f"cannot read the {what} {path}: {e}")
    finally:
        os.close(fd)


def round_files(folder: Path) -> list[Path]:
    """The numbered rounds kept in `folder` (001.md, 002.md, ...), in order."""
    if not folder.is_dir():
        return []
    return sorted(f for f in folder.iterdir() if f.is_file() and core.ROUND_FILE.match(f.name))


def keep_round(folder: Path, text: str) -> int:
    """Write `text` as the next numbered round in `folder` and return its number."""
    folder.mkdir(parents=True, exist_ok=True)
    round_ = 1 + max((int(f.name[:3]) for f in round_files(folder)), default=0)
    (folder / f"{round_:03d}.md").write_text(text)
    return round_


def write_atomic(path: Path, data: bytes) -> None:
    """Write `data` to `path` atomically: staged beside it, then moved into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        staged.replace(path)


def rejected_commits(neb: nebula_store.Nebula, pid: str, ph: dict) -> set[str]:
    if "rejected_shas" in ph:
        return set(ph["rejected_shas"])
    # Older state keeps a count of failures under the current spec. Read back that
    # many failures to recover their latest verdicts without reviving older reviews.
    failures = ph.get("fails_since_start", 0)
    history = neb.judgements_dir / f"{pid}.jsonl"
    if not failures or not history.exists():
        return set()
    verdicts = {}
    for line in reversed(history.read_text().splitlines()):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not _judgement_readable(record) or record["kind"] != "review":
            continue
        verdicts.setdefault(record["sha"], record["verdict"])
        if record["verdict"] == "fail":
            failures -= 1
            if not failures:
                break
    return {sha for sha, verdict in verdicts.items() if verdict == "fail"}


REPORT_HEADER = re.compile(r"^(criteria|proof|blocking issues|suggestions):\s*(.*)$", re.I)
PROOF_FAIL = re.compile(r"^proof:\s*fail(?:[:\- ]|$)\s*[:-]?\s*(.*)$", re.I)

EMPTY_ITEM = re.compile(r"none[.,;:!]*(?:$|\s*\(|\s+catch:)", re.I)


def _empty_item(text: str) -> bool:
    """True for a "none" item: `none`, `None.`, `none (nothing blocks)`, `none Catch: ...`.
    An item that only starts with the word, such as `none of the tests run`, is not empty."""
    return EMPTY_ITEM.match(text.strip()) is not None


def review_findings(report: str) -> dict:
    """The failed criteria, the failed Proof line's text (or None) and the blocking
    issues of a reviewer's report. Tolerant: bold, blank lines and a preamble are
    fine, and a report with no recognisable structure just has no findings."""
    criteria: list[str] = []
    blocking: list[str] = []
    proof: list[str] | None = None
    section, current = None, None   # current: the list the last line was appended to
    column = None                   # the column of the current section's list items
    for raw in report.splitlines():
        line = raw.replace("**", "")
        stripped = line.strip()
        header = REPORT_HEADER.match(stripped)
        if header:
            section, current, column = header.group(1).lower(), None, None
            if section == "proof":
                fail = PROOF_FAIL.match(stripped)
                if fail and proof is None:
                    proof = [fail.group(1).strip()]
                    current = proof
            elif section == "blocking issues" and header.group(2).strip():
                blocking.append(header.group(2).strip())
            continue
        if not stripped:
            continue
        indent = len(line) - len(line.lstrip())
        if section in ("criteria", "blocking issues") and (stripped == "-" or stripped.startswith("- ")) \
                and (current is None or column is None or indent <= column):
            target = criteria if section == "criteria" else blocking
            target.append(stripped[1:].strip())
            current = target
            if column is None or indent < column:
                column = indent
        elif current is not None and indent > (column or 0):
            current[-1] += " " + stripped
        else:
            current = None
    return {
        "failed_criteria": [c for c in criteria if re.match(r"^\[FAIL\]", c, re.I) and not _empty_item(c)],
        "proof_failure": proof[0].strip() if proof is not None else None,
        "blocking": [b for b in blocking if b and not _empty_item(b)],
    }


FAILED_ITEM = re.compile(r"^\[FAIL\]\s*D(\d+)\b", re.I)


def failed_done_when(report: str) -> list[int]:
    """The sorted distinct numbers n of a phase review's `[FAIL] D<n>` Criteria lines."""
    return sorted({int(m.group(1)) for c in review_findings(report)["failed_criteria"]
                   if (m := FAILED_ITEM.match(c))})


def review_round(neb_name: str, phase: str, path: Path, round_: int | None = None) -> dict:
    """One recorded review round (reviews/<phase>/<NNN>.md, numbered by its name, or
    another file written by `review` given its round number) with its findings."""
    first, _, report = path.read_text(errors="replace").partition("\n")
    m = re.match(r"Verdict: (pass|fail) at (\S+)", first)
    if not m:   # not written by `review`; read the reviewer's own verdict line if any
        report = path.read_text(errors="replace")
        body = re.search(r"^\W*VERDICT:\W*(PASS|FAIL)", report, re.I | re.M)
        verdict, sha = (body.group(1).lower() if body else "fail"), ""
    else:
        verdict, sha = m.group(1), m.group(2)
    number = int(path.name[:3]) if round_ is None else round_
    return {"nebula": neb_name, "phase": phase, "round": number, "sha": sha,
            "verdict": verdict, **review_findings(report)}


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _judgement_readable(record) -> bool:
    """Whether a judgements/<phase>.jsonl record has every key the page and
    judge.pair_reviews read, with the types they use. A line cut short by a judge
    killed mid-write, or any other bad line, fails and is skipped."""
    if not isinstance(record, dict) or not isinstance(record.get("sha"), str):
        return False
    if record.get("kind") == "review":
        return isinstance(record.get("verdict"), str)
    if record.get("kind") != "judge" or "error" not in record:
        return False
    from quasar_core import judge
    if record.get("profile") in judge.TYPED_PROFILES:
        return judge.readable_record(record)
    if record["error"] is not None:
        return True
    verdict, answers = record.get("verdict"), record.get("answers")
    return (isinstance(record.get("decision"), str) and isinstance(record.get("model"), str)
            and isinstance(verdict, dict) and _is_number(verdict.get("accept"))
            and isinstance(answers, dict) and all(_is_number(p) for p in answers.values()))
