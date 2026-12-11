"""Running a phase's checks and capturing its proof, with the secret scan and diffs.

Commands run in a clean checkout; captured proof files are verified and archived;
the likely-secrets scan reads both the proof and the phase's diff."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
from pathlib import Path

from quasar_core import core
from quasar_core import gitops
from quasar_core import nebula_store
from quasar_core import review_records


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# Likely secrets: a few well-known token formats, each searched in one line of text.
SECRET_KINDS = (
    ("aws-access-key", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])")),
    ("github-token", re.compile(
        r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("anthropic-key", re.compile(r"(?<![A-Za-z0-9_-])sk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai-key", re.compile(r"(?<![A-Za-z0-9_-])sk-(?!ant-)[A-Za-z0-9_-]{20,}")),
    ("slack-token", re.compile(r"(?<![A-Za-z0-9_-])xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
)
DIFF_SECRETS_SHOWN = 50  # diff lines the proof's likely-secrets section lists


@contextlib.contextmanager
def clean_checkout(neb: nebula_store.Nebula, pid: str, sha: str):
    """A temporary worktree holding exactly `sha`: no untracked or ignored files."""
    neb.checkouts_dir.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(dir=neb.checkouts_dir, prefix=f"{pid}-"))
    try:
        gitops.git("worktree", "add", "--detach", str(path), sha, cwd=neb.repo)
        yield path
    finally:
        gitops.git("worktree", "remove", "--force", str(path), cwd=neb.repo, check=False)
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            gitops.git("worktree", "prune", cwd=neb.repo, check=False)


def command_env() -> dict[str, str]:
    """The environment for commands, with color off so it can't break checks."""
    env = {k: v for k, v in os.environ.items() if k not in ("FORCE_COLOR", "CLICOLOR_FORCE")}
    return {**env, "NO_COLOR": "1", "CLICOLOR": "0", "PYTHON_COLORS": "0", "PY_COLORS": "0",
            "CARGO_TERM_COLOR": "never"}


def run_shell(command: str, cwd: Path, timeout: int, env: dict[str, str]) -> tuple[int | None, str]:
    """Run a command with no input in `env`. Returns (exit code, output); the code is
    None if it timed out. Anything it left running in its process group is killed."""
    # Output goes to a file, not a pipe: a leftover process holding a pipe open
    # would keep us waiting after the command itself had ended.
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(["bash", "-c", command], cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        # Popen.wait(timeout) polls with sleeps of up to 50ms; a thread blocked
        # in wait() returns the moment the command exits.
        waiter = threading.Thread(target=proc.wait)
        waiter.start()
        try:
            waiter.join(timeout)
            code = None if waiter.is_alive() else proc.returncode
        finally:
            # macOS can raise PermissionError when the group is already gone.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.kill()
            proc.wait()
            waiter.join()
        out.seek(0)
        return code, out.read().decode(errors="replace")


def print_failure(scope: str, command: str, code: int | None, lines: list[str],
                  timeout: int, tail: int) -> None:
    reason = f"timed out after {timeout}s" if code is None else f"exit {code}"
    print(redact_secrets(f"FAIL [{scope}] {command} ({reason})"))
    for line in lines[-tail:]:
        print(f"    {redact_secrets(line)}")


def secret_kinds(line: str) -> list[str]:
    """The kinds of likely secret in one line, in SECRET_KINDS order."""
    return [kind for kind, pattern in SECRET_KINDS if pattern.search(line)]


def redact_secrets(text: str) -> str:
    """`text` with each likely secret replaced by `[redacted <kind>]`."""
    for kind, pattern in SECRET_KINDS:
        text = pattern.sub(f"[redacted {kind}]", text)
    return text


def proof_secrets(proof: str) -> list[tuple[str, str]]:
    """Each command of a proof whose output holds a likely secret, with the kinds found,
    joined by ", ". Only the output inside each command's fence is read, never the
    headings or the Commit line. The sandbox runtime's proof has the same format, with
    step labels as headings and only the approved `<label> pass` rows as output, so the
    same scan covers it, though few kinds can match a label."""
    found = []
    from quasar_core import judge
    for command in judge.parse_proof(proof)[1]:
        kinds = {kind for line in command.lines for kind in secret_kinds(line)}
        if kinds:
            found.append((command.command, ", ".join(k for k, _ in SECRET_KINDS if k in kinds)))
    return found


def diff_secrets(diff: str) -> list[str]:
    """One `` - `<file>:<line>` <kinds> `` item per added line of a `git diff` that holds a
    likely secret, numbered as in the new file."""
    found, path, number, in_hunk = [], None, 0, False
    for line in diff.split("\n"):   # not splitlines(): a \r or \f in a file is not a line break
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif line.startswith("@@ "):
            hunk = re.match(r"^@@ -\S+ \+(\d+)", line)
            if hunk:
                number, in_hunk = int(hunk.group(1)), True
        elif not in_hunk:
            # git ends the name with a tab when it holds a space, and quotes unusual names.
            if line.startswith("+++ b/"):
                path = line[len("+++ b/"):].removesuffix("\t")
            elif line.startswith('+++ "b/'):
                path = '"' + line[len('+++ "b/'):].removesuffix("\t")
        elif line.startswith("+"):
            kinds = secret_kinds(line[1:])
            if kinds:
                found.append(f"- `{path}:{number}` {', '.join(kinds)}")
            number += 1
        elif line.startswith(" "):
            number += 1
    return found


def diff_secrets_section(neb: nebula_store.Nebula, sha: str) -> str:
    """The proof's section listing likely secrets the phase's diff adds, never their values."""
    try:
        found = diff_secrets(phase_diff(neb, sha)[0])
    except core.QuasarError as error:
        body = [f"Could not read the phase's diff: {' '.join(core.error_text(error).split())}"]
    else:
        body = found[:DIFF_SECRETS_SHOWN] or ["none"]
        if len(found) > DIFF_SECRETS_SHOWN:
            body.append(f"- ... and {len(found) - DIFF_SECRETS_SHOWN} more")
    return "\n".join(["", "## Likely secrets in the diff", "", *body, ""])


def run_command(scope: str, command: str, cwd: Path, timeout: int, tail: int,
                env: dict[str, str]) -> bool:
    code, output = run_shell(command, cwd, timeout, env)
    if code == 0:
        print(f"pass [{scope}] {command}")
        return True
    print_failure(scope, command, code, output.strip().splitlines(), timeout, tail)
    return False


def frozen_phase(neb, phases, state, pid):
    """Validate a passed phase without replacing its reviewed evidence."""
    ph = state["phases"][pid]
    sha = ph.get("commit")
    if (ph["status"] != "passed" or not sha or ph.get("approved_sha") != sha
            or ph.get("spec_hash") != phases[pid]["hash"]):
        raise core.QuasarError("isolated phase no longer has current frozen review evidence")
    from quasar_core import sbx_pilot
    sbx_pilot.validate_evidence(neb, state, ph, sha)
    verified_proof(neb, pid, ph, sha)
    return ph


def run_proof(phase: dict, checkout: Path, head: str, timeout: int, tail: int,
              env: dict[str, str]) -> tuple[str | None, list[dict]]:
    """Run the phase's proof commands in a checkout of `head`. Returns the proof
    document, or None if a command failed, printed more than PROOF_KEEP_LINES lines
    or changed the checked-out code, and what failed as {"scope": "proof", "command"}
    entries."""
    parts = [f"# Proof: {phase['title']}", "", f"Commit: `{head}`", ""]
    failed = []
    for command in phase["proof"]:
        code, output = run_shell(command, checkout, timeout, env)
        lines = ANSI_RE.sub("", output).rstrip().splitlines()
        parts += [f"## `{command}`", "", f"exit {code}", "", "````text", *lines, "````", ""]
        too_long = len(lines) > core.PROOF_KEEP_LINES
        if code == 0 and not too_long:
            print(f"proof [0] {command}")
            continue
        failed.append({"scope": "proof", "command": command})
        if code != 0:
            print_failure("proof", command, code, lines, timeout, tail)
        if too_long:
            print(f"FAIL [proof] {command} printed {len(lines)} lines, more than the "
                  f"{core.PROOF_KEEP_LINES} a proof keeps per command; filter the output in the "
                  "proof command (for example with grep or tail) so its result is not cut off")
    changed = gitops.git("status", "--porcelain", "--untracked-files=no", cwd=checkout)
    if changed:
        failed.append({"scope": "proof", "command": "(changed tracked files)"})
        print("FAIL [proof] setup, check or proof commands changed tracked files; "
              "they must leave the code as committed:")
        print(changed)
    if gitops.git("rev-parse", "HEAD", cwd=checkout) != head:
        failed.append({"scope": "proof", "command": "(moved the checkout)"})
        print("FAIL [proof] setup, check or proof commands moved the checkout to another commit")
    return (None if failed else "\n".join(parts)), failed


def checks_at_start(neb: nebula_store.Nebula, pid: str, started: dict, setup: list[str], checks: list[str],
                    timeout: int, env: dict[str, str]) -> dict:
    """Which of the phase's checks pass in a clean checkout of the commit the phase
    started from, after `setup`. Quiet: nothing is printed. Reuses the result cached
    in the phase's state while the start commit and the checks are unchanged."""
    sha = started["start_sha"]
    cached = started.get("start_check")
    if cached and cached["sha"] == sha and cached["checks"] == checks:
        return cached
    passed, error = [], None
    try:
        with clean_checkout(neb, pid, sha) as checkout:
            for command in setup:
                code, _ = run_shell(command, checkout, timeout, env)
                if code != 0:
                    reason = f"timed out after {timeout}s" if code is None else f"exit {code}"
                    error = f"setup command `{command}` failed ({reason})"
                    break
            else:
                passed = [c for c in checks if run_shell(c, checkout, timeout, env)[0] == 0]
    except core.QuasarError as e:
        error = f"could not check out the start commit ({core.error_text(e).strip().splitlines()[-1]})"
    return {"sha": sha, "checks": checks, "passed": passed, "error": error}


def start_check_section(result: dict) -> str:
    """The proof's closing section: which phase checks already passed at the start commit."""
    if result["error"]:
        body = [f"Could not run the phase checks there: {result['error']}."]
    elif result["passed"]:
        body = ["These phase checks already passed there, so they don't test this phase's "
                "change (they may still be useful guards):", "",
                *(f"- `{c}`" for c in result["passed"])]
    else:
        body = ["Every phase check failed there, so each one tests this phase's change."]
    return "\n".join(["", "## Phase checks at the start commit", "",
                      f"Start commit: `{result['sha']}`", "", *body, ""])


def verified_proof(neb: nebula_store.Nebula, pid: str, ph: dict, sha: str) -> str:
    """The proof `check` captured at `sha`. Raises if it is missing or was edited."""
    path = neb.proofs_dir / f"{pid}.md"
    data = path.read_bytes() if path.exists() else None
    if (data is None or ph.get("checked_sha") != sha
            or ph.get("proof_hash") != hashlib.sha256(data).hexdigest()):
        raise core.QuasarError(f"proof for {pid} is missing, was edited, or is for another commit. "
                               "If the phase is still running, run `check` again.")
    return data.decode()


def proof_for_pr(neb: nebula_store.Nebula, pid: str, ph: dict) -> str | None:
    """A passed phase's verified proof, trimmed for a pull request body."""
    if ph.get("status") != "passed":
        return None
    text = verified_proof(neb, pid, ph, ph["commit"])
    out, inside, shown = [], False, 0
    for line in text.splitlines()[2:]:   # drop the '# Proof' title
        if line.startswith("````"):
            if inside and shown > core.PROOF_PR_LINES:
                out.append(f"... (trimmed; full output in the nebula's proofs/{pid}.md)")
            inside, shown = not inside, 0
            out.append(line)
            continue
        if inside:
            shown += 1
            if shown > core.PROOF_PR_LINES:
                continue
        out.append("##" + line if not inside and line.startswith("## ") else line)
    return "\n".join(out).strip()


def phase_changes(neb: nebula_store.Nebula, sha: str) -> bytes:
    """The phase's changed lines per file, without what a clean rebase alters (blob
    ids, line numbers and the unchanged lines around each change), so a neighbouring
    edit from another phase doesn't count. Only changed lines are compared: the same
    change moved elsewhere in a file compares as equal. File names, added and removed
    files, modes, whitespace and binary content stay exact. `git patch-id` isn't used
    because by default it ignores whitespace, which can change what code does."""
    base = gitops.git("merge-base", gitops.branch_ref(neb.branch), sha, cwd=neb.repo)
    proc = gitops.run_git(
        "diff", "--binary", "--full-index", "--no-renames", "--no-color",
        "--no-ext-diff", "--no-textconv", "--submodule=short", "--ignore-submodules=none",
        "--diff-algorithm=myers", "--unified=0", "--inter-hunk-context=0",
        "--src-prefix=a/", "--dst-prefix=b/", base, sha, cwd=neb.repo, capture_output=True)
    if proc.returncode != 0:
        raise core.QuasarError("git diff failed:\n" + proc.stderr.decode(errors="replace").strip())
    # Lines of file content start with ' ', '+' or '-', so these match only headers.
    return re.sub(rb"(?m)^@@ .*$", b"@@", re.sub(rb"(?m)^index .*\n", b"", proc.stdout))


def phase_diff(neb: nebula_store.Nebula, sha: str) -> tuple[str, str]:
    """The phase's diff against where it left the nebula branch, for a reader, and
    its changed paths as `git diff --name-status -z` lists them. Renames are a
    delete plus an add."""
    base = gitops.git("merge-base", gitops.branch_ref(neb.branch), sha, cwd=neb.repo)
    out = []
    for extra in ([], ["--name-status", "-z"]):
        proc = gitops.run_git("diff", "--no-renames", "--no-color", "--no-ext-diff", *extra, base, sha,
                              cwd=neb.repo, capture_output=True)
        if proc.returncode != 0:
            raise core.QuasarError("git diff failed:\n" + proc.stderr.decode(errors="replace").strip())
        out.append(proc.stdout.decode(errors="replace"))
    return out[0], out[1]


def resolve_on_branch(neb: nebula_store.Nebula, ph: dict, ref: str) -> str:
    phase_ref = gitops.branch_ref(ph["branch"])
    revision = gitops.branch_ref(ref) if ref in (ph["branch"], neb.branch) else ref
    sha = gitops.git("rev-parse", "--verify", f"{revision}^{{commit}}", cwd=neb.repo)
    if not gitops.is_ancestor(neb.repo, sha, phase_ref):
        raise core.QuasarError(f"{ref} is not on {ph['branch']}")
    return sha


def keep_check_proof(folder: Path, data: bytes) -> Path:
    """Archive a captured proof as the next numbered file in `folder`, never replacing one.
    The caller holds the nebula lock, so no other check numbers a file at the same time."""
    round_ = 1 + max((int(f.name[:3]) for f in review_records.round_files(folder)), default=0)
    path = folder / f"{round_:03d}.md"
    review_records.write_atomic(path, data)
    return path
