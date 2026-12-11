"""An audit's records, behind `quasar.py audit`: its scope, the reviewers' findings,
the merged issues, the verifiers' results, throwaway checkouts for verifiers and the
report.

An audit lives under QUASAR_HOME in `<repo key>/audits/<id>/`, beside the
repository's nebulas. Every record is checked against its shape before it is stored,
and every string in it has local paths replaced, so nothing kept or reported names
the user's machine.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from quasar_core import core
from quasar_core import gitops
from quasar_core import nebula_store
from quasar_core import review_doc
from quasar_core import review_records
from quasar_core.core import QuasarError
from quasar_core.gitops import git

NAME_RE = core.NAME_RE
SEVERITIES = ("bug", "risk", "nit")
KINDS = ("behaviour", "safety", "docs", "dead-code")
OUTCOMES = ("confirmed", "refuted", "unconfirmed")

# A shape is str (a string), a tuple (one of these strings), a one-item list (a
# list of that shape) or a dict (exactly these keys, each with its shape).
FINDINGS_SHAPE = {"reviewer": str, "lens": str, "findings": [
    {"title": str, "location": str, "severity": SEVERITIES, "what": str, "reproduce": str}]}
ISSUES_SHAPE = {"issues": [
    {"finding_ids": [str], "title": str, "location": str, "description": str,
     "severity": SEVERITIES}]}
VERIFICATIONS_SHAPE = {"results": [
    {"issue": str, "kind": KINDS, "outcome": OUTCOMES, "files": [{"path": str, "content": str}],
     "command": str, "output": str, "explanation": str}]}
SHAPES = {"findings": FINDINGS_SHAPE, "issues": ISSUES_SHAPE,
          "verifications": VERIFICATIONS_SHAPE}


def shape_problem(value, shape, where: str) -> str | None:
    """The first way `value` differs from `shape`, or None when it matches."""
    if shape is str:
        return None if isinstance(value, str) else f"{where} must be a string"
    if isinstance(shape, tuple):
        if isinstance(value, str) and value in shape:
            return None
        return f"{where} must be one of {', '.join(shape)}"
    if isinstance(shape, list):
        if not isinstance(value, list):
            return f"{where} must be a list"
        for i, item in enumerate(value):
            problem = shape_problem(item, shape[0], f"{where}[{i}]")
            if problem:
                return problem
        return None
    if not isinstance(value, dict):
        return f"{where} must be an object"
    for key in shape:
        if key not in value:
            return f"{where} is missing {key!r}"
    for key in value:
        if key not in shape:
            return f"{where} has unknown key {key!r}"
    for key, sub in shape.items():
        problem = shape_problem(value[key], sub, f"{where}.{key}")
        if problem:
            return problem
    return None


def checked_name(name: str, what: str) -> str:
    if not NAME_RE.match(name):
        raise QuasarError(f"{what} {name!r} must be lowercase letters, digits and '-', "
                          "starting with a letter or digit")
    return name


# --------------------------------------------------------------------------
# Where an audit lives
# --------------------------------------------------------------------------

def audits_dir(repo: Path) -> Path:
    return nebula_store.quasar_home() / nebula_store.repo_key(repo) / core.AUDITS


class Audit:
    def __init__(self, audit_id: str, cwd: str | Path = "."):
        self.id = checked_name(audit_id, "audit id")
        self.repo = gitops.repo_root(cwd)
        self.dir = audits_dir(self.repo) / audit_id
        if not (self.dir / "scope.json").is_file():
            raise QuasarError(f"no audit {audit_id} for this repository")
        self.checkouts_dir = self.dir / "checkouts"
        self.findings_dir = self.dir / "findings"
        self.issues_path = self.dir / "issues.json"
        self.verifications_path = self.dir / "verifications.json"

    @contextlib.contextmanager
    def lock(self):
        with open(self.dir / ".lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def scope(self) -> dict:
        return json.loads((self.dir / "scope.json").read_text())

    def findings(self) -> dict[str, dict]:
        """Recorded findings by reviewer, in reviewer order."""
        if not self.findings_dir.is_dir():
            return {}
        return {p.stem: json.loads(p.read_text()) for p in sorted(self.findings_dir.glob("*.json"))}

    def issues(self) -> list[dict]:
        if not self.issues_path.is_file():
            return []
        return json.loads(self.issues_path.read_text())["issues"]

    def verifications(self) -> dict[str, dict]:
        if not self.verifications_path.is_file():
            return {}
        return {r["issue"]: r for r in json.loads(self.verifications_path.read_text())["results"]}

    def checkouts(self) -> list[Path]:
        if not self.checkouts_dir.is_dir():
            return []
        return sorted(p for p in self.checkouts_dir.iterdir() if p.is_dir())


def write_json(path: Path, data) -> None:
    """Write `data` as JSON in one step, so a reader never sees half a record."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# No local paths
# --------------------------------------------------------------------------

def _forms(path: Path) -> list[str]:
    """`path` as given, resolved and without macOS's /private prefix (`pwd` shows
    /private/var for /var), longest first."""
    forms = {str(path), os.path.realpath(path)}
    forms |= {f.removeprefix("/private") for f in forms if f.startswith("/private/")}
    return sorted((f.rstrip("/") for f in forms if f.rstrip("/")), key=len, reverse=True)


def _pattern(forms: list[str], tail: str = "") -> re.Pattern:
    return re.compile("(?:" + "|".join(re.escape(f) for f in forms) + ")" + tail + r"(?![\w-])")


def place(path: Path, token: str, tail: str = "") -> tuple[re.Pattern, str]:
    """A rewriting step: every form of `path` (followed by `tail`) becomes `token`."""
    return _pattern(_forms(path), tail), token


def local_path_rewriter(repo: Path, first: list[tuple[re.Pattern, str]]):
    """A function that replaces local paths in a string: each step of `first`, then
    the repository with <repo> and the home directory with ~, in that order and each
    longest form first."""
    top = Path(git("rev-parse", "--show-toplevel", cwd="."))
    steps = [
        *first,
        (_pattern(sorted(set(_forms(repo) + _forms(top)), key=len, reverse=True)), "<repo>"),
        place(Path.home(), "~"),
    ]

    def rewrite(text: str) -> str:
        for pattern, token in steps:
            text = pattern.sub(token, text)
        return text
    return rewrite


def path_rewriter(audit: Audit):
    """Local paths replaced: the audit's checkouts with <checkout>, the rest of the
    audit folder with <audit>, then the repository and the home directory."""
    return local_path_rewriter(audit.repo, [
        place(audit.dir, "<checkout>", r"/checkouts/[a-z0-9][a-z0-9-]*"),
        place(audit.dir, "<audit>"),
    ])


def scrub(value, rewrite):
    """`value` with every string in it passed through `rewrite`."""
    if isinstance(value, str):
        return rewrite(value)
    if isinstance(value, list):
        return [scrub(v, rewrite) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v, rewrite) for k, v in value.items()}
    return value


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def resolve_commit(ref: str) -> str:
    sha = git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=".", check=False)
    if not sha:
        raise QuasarError(f"git can't resolve {ref!r} to a commit")
    return sha


def scope_paths(paths: list[str]) -> list[str]:
    """The paths repository-relative, in order without repeats; [] means the whole
    repository."""
    top = Path(git("rev-parse", "--show-toplevel", cwd=".")).resolve()
    out: list[str] = []
    for p in paths:
        full = (Path.cwd() / p).resolve()
        try:
            rel = full.relative_to(top)
        except ValueError:
            raise QuasarError(f"path {p!r} is outside the repository")
        if not rel.parts:
            return []
        if rel.as_posix() not in out:
            out.append(rel.as_posix())
    return out


def start(range_: str | None, paths: list[str]) -> dict:
    repo = gitops.repo_root(".")
    if range_ is not None:
        a, sep, b = range_.partition("..")
        if not sep or not a or not b or b.startswith("."):
            raise QuasarError(f"range {range_!r} must be A..B")
        base = resolve_commit(a)
        sha = resolve_commit(b)
        range_ = f"{base}..{sha}"
    else:
        sha = resolve_commit("HEAD")
    scope = {"sha": sha, "range": range_, "paths": scope_paths(paths)}
    root = audits_dir(repo)
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    audit_id, n = stamp, 1
    while True:
        try:
            (root / audit_id).mkdir()
            break
        except FileExistsError:
            n += 1
            audit_id = f"{stamp}-{n}"
    write_json(root / audit_id / "scope.json", scope)
    return {"id": audit_id, "dir": str(root / audit_id), **scope}


def checkout(audit: Audit, name: str) -> Path:
    checked_name(name, "checkout name")
    target = audit.checkouts_dir / name
    with audit.lock():
        if target.exists():
            raise QuasarError(f"checkout {name} is already used in audit {audit.id}")
        audit.checkouts_dir.mkdir(exist_ok=True)
        git("worktree", "add", "--detach", str(target), audit.scope()["sha"], cwd=audit.repo)
    return target


def load_record(path: str, kind: str):
    text = review_records.read_report(path, f"{kind} file")
    try:
        data = json.loads(text)
    except ValueError as e:
        raise QuasarError(f"{kind} file {path} is not JSON: {e}")
    problem = shape_problem(data, SHAPES[kind], kind)
    if problem:
        raise QuasarError(f"refusing {kind} file {path}: {problem}")
    return data


def record_findings(audit: Audit, data: dict) -> list[str]:
    reviewer = checked_name(data["reviewer"], "reviewer id")
    if audit.issues_path.exists():
        raise QuasarError("issues are already recorded; findings can no longer change")
    findings = [{"id": f"{reviewer}-{i}", **f} for i, f in enumerate(data["findings"], 1)]
    write_json(audit.findings_dir / f"{reviewer}.json",
               {"reviewer": reviewer, "lens": data["lens"], "findings": findings})
    return [f["id"] for f in findings]


def record_issues(audit: Audit, data: dict) -> list[str]:
    if audit.verifications_path.exists():
        raise QuasarError("verifications are already recorded; issues can no longer change")
    known = [f["id"] for rec in audit.findings().values() for f in rec["findings"]]
    placed: dict[str, int] = {}
    for n, issue in enumerate(data["issues"], 1):
        if not issue["finding_ids"]:
            raise QuasarError(f"issue {n} lists no finding ids")
        for fid in issue["finding_ids"]:
            if fid not in known:
                raise QuasarError(f"issue {n} lists unknown finding id {fid!r}")
            if fid in placed:
                raise QuasarError(f"finding {fid} is in issue {placed[fid]} and issue {n}; "
                                  "each finding belongs to exactly one issue")
            placed[fid] = n
    missing = [fid for fid in known if fid not in placed]
    if missing:
        raise QuasarError(f"findings in no issue: {', '.join(missing)}; each finding belongs to "
                          "exactly one issue")
    issues = [{"id": f"I{n}", **issue} for n, issue in enumerate(data["issues"], 1)]
    write_json(audit.issues_path, {"issues": issues})
    return [f"{i['id']} {i['severity']}" for i in issues]


def record_verifications(audit: Audit, data: dict) -> list[str]:
    ids = {i["id"] for i in audit.issues()}
    if not ids:
        raise QuasarError("record issues before verifications")
    results = audit.verifications()
    for n, result in enumerate(data["results"]):
        if result["issue"] not in ids:
            raise QuasarError(f"results[{n}].issue {result['issue']!r} is not a recorded issue")
    for result in data["results"]:
        results[result["issue"]] = result
    order = sorted(results, key=lambda i: int(i[1:]))
    write_json(audit.verifications_path, {"results": [results[i] for i in order]})
    return [f"{i} {results[i]['outcome']}" for i in order]


def record(audit: Audit, kind: str, path: str) -> list[str]:
    data = load_record(path, kind)
    with audit.lock():
        data = scrub(data, path_rewriter(audit))
        return {"findings": record_findings, "issues": record_issues,
                "verifications": record_verifications}[kind](audit, data)


def clean(audit: Audit) -> int:
    with audit.lock():
        removed = audit.checkouts()
        for path in removed:
            git("worktree", "remove", "--force", str(path), cwd=audit.repo, check=False)
        shutil.rmtree(audit.checkouts_dir, ignore_errors=True)
        git("worktree", "prune", cwd=audit.repo, check=False)
    return len(removed)


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------

def report_data(audit: Audit) -> dict:
    """Issues sorted into the report's groups, and the per-reviewer tally."""
    findings = audit.findings()
    owner = {f["id"]: reviewer for reviewer, rec in findings.items() for f in rec["findings"]}
    verified = audit.verifications()
    groups: dict[str, list[dict]] = {g: [] for g in ("confirmed", "unconfirmed", "refuted",
                                                    "unverified", "nit")}
    for issue in audit.issues():
        issue = {**issue, "reviewers": sorted({owner[f] for f in issue["finding_ids"]}),
                 "verification": verified.get(issue["id"])}
        if issue["severity"] == "nit":
            groups["nit"].append(issue)
        elif issue["verification"] is None:
            groups["unverified"].append(issue)
        else:
            groups[issue["verification"]["outcome"]].append(issue)
    tally = []
    for reviewer, rec in findings.items():
        mine = [i for i in groups["confirmed"] if reviewer in i["reviewers"]]
        tally.append({"reviewer": reviewer, "lens": rec["lens"], "findings": len(rec["findings"]),
                      "confirmed": len(mine),
                      "only": sum(i["reviewers"] == [reviewer] for i in mine)})
    return {"groups": groups, "tally": tally}


def counts_line(data: dict) -> str:
    g = data["groups"]
    total = sum(len(v) for v in g.values())
    return (f"{review_doc._plural(total, 'issue')}: {len(g['confirmed'])} confirmed, {len(g['unconfirmed'])} unconfirmed, "
            f"{len(g['refuted'])} refuted, {len(g['unverified'])} not yet verified, "
            f"{review_doc._plural(len(g['nit']), 'nit')}")


def _one_line(issue: dict) -> str:
    who = ", ".join(issue["reviewers"])
    return (f"- {issue['id']} ({issue['severity']}) {review_doc._code_span(issue['location'])}: "
            f"{issue['title']} (found by {who})")


def _code(text: str, lang: str = "") -> str:
    return review_doc._fenced(text.splitlines() or [""], lang)


def report_lines(audit: Audit, data: dict) -> list[str]:
    scope = audit.scope()
    g = data["groups"]
    where = ", ".join(review_doc._code_span(p) for p in scope["paths"]) or "the whole repository"
    L = [f"# Audit {audit.id}", "",
         f"Commit {scope['sha']}" + (f", changes in {review_doc._code_span(scope['range'])}"
                                     if scope["range"] else "") + f"; scope: {where}.", "",
         counts_line(data) + ".", "", "## Confirmed issues", ""]
    if not g["confirmed"]:
        L += ["None.", ""]
    for issue in g["confirmed"]:
        v = issue["verification"]
        L += [f"### {issue['id']}: {issue['title']}", "",
              f"- Location: {review_doc._code_span(issue['location'])}",
              f"- Severity: {issue['severity']}", f"- Kind: {v['kind']}",
              f"- Found by: {', '.join(issue['reviewers'])}", "", v["explanation"], ""]
        for f in v["files"]:
            L += [f"File written: {review_doc._code_span(f['path'])}", "", _code(f["content"]), ""]
        L += ["Command:", "", _code(v["command"], "bash"), "", "Output:", "",
              _code(v["output"], "text"), ""]
    for key, title in (("unconfirmed", "Unconfirmed issues"), ("refuted", "Refuted issues"),
                       ("unverified", "Not yet verified"), ("nit", "Nits (not verified)")):
        L += [f"## {title}", ""] + ([_one_line(i) for i in g[key]] or ["None."]) + [""]
    L += ["## Reviewers", "",
          "Confirmed issues each reviewer found, and how many of those only it found.", "",
          "| reviewer | lens | findings | confirmed | only it |", "| --- | --- | --- | --- | --- |"]
    L += [f"| {review_doc._cell(t['reviewer'])} | {review_doc._cell(t['lens'])} | {t['findings']} | "
          f"{t['confirmed']} | {t['only']} |" for t in data["tally"]]
    return L


def report(audit: Audit) -> tuple[Path, str]:
    with audit.lock():
        data = report_data(audit)
        path = audit.dir / "report.md"
        path.write_text("\n".join(report_lines(audit, data)) + "\n")
    return path, counts_line(data)
