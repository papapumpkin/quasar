"""Trusted host-side coordinator for Quasar's single-account sbx pilot."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlsplit

from quasar_core import core
from quasar_core import gitops
from quasar_core import ledger
from quasar_core import nebula_store
from quasar_core.sbx_git import Git, WORKSPACE, TREE_LIMIT
from quasar_core.sbx_runtime import CODEX_VERSION, HOST, SHA, BoundaryError, Runtime, bounded, digest, require, trusted_json


PROFILE_KEYS = {"https", "private_snapshots", "publish_remote", "publish_ref"}
QUALIFIED_POLICY = "8aa6576740f0550f0d13b33281ce884fb0bcd721f84661d09d984062e17d6246"
SHELL_PREFIX = ["sh", "-c", 'cd "$1" && exec sh -c "$2"', "quasar", WORKSPACE]


def open_runtime(state):
    owner = os.geteuid()
    source = os.environ.get("QUASAR_SBX_PROFILE")
    evidence = os.environ.get("QUASAR_SBX_EVIDENCE")
    sbx = shutil.which("sbx")
    codex = shutil.which("codex")
    require(source and evidence and sbx and codex, "configure the operator sbx profile, evidence and runtime")
    code, version, _ = bounded([codex, "--version"])
    require(code == 0 and version.strip() == CODEX_VERSION, "Codex version was not qualified")
    profile = trusted_json(Path(source), owner)
    require(set(profile) == PROFILE_KEYS and type(profile["https"]) is list
            and len(profile["https"]) <= 24 and type(profile["private_snapshots"]) is list
            and len(profile["private_snapshots"]) <= 4, "invalid fixed sbx profile")
    for host in profile["https"]:
        require(type(host) is str and HOST.fullmatch(host) and not re.fullmatch(r"[\d.]+", host)
                and not host.endswith((".local", ".internal", ".localhost"))
                and not any(host == d or host.endswith("." + d) for d in ("openai.com", "chatgpt.com")),
                "unapproved HTTPS host in profile")
    for snapshot in profile["private_snapshots"]:
        require(type(snapshot) is dict and set(snapshot) == {"archive", "commit", "sha256"}
                and isinstance(snapshot["archive"], str) and Path(snapshot["archive"]).is_absolute()
                and SHA.fullmatch(snapshot["commit"]) and re.fullmatch(r"[a-f0-9]{64}", snapshot["sha256"]),
                "invalid pinned private snapshot")
    require(isinstance(profile["publish_remote"], str) and isinstance(profile["publish_ref"], str),
            "invalid isolated publication destination")
    remote = urlsplit(profile["publish_remote"])
    require(remote.scheme == "https" and remote.netloc == remote.hostname
            and remote.hostname and HOST.fullmatch(remote.hostname) and not (remote.query or remote.fragment)
            and re.fullmatch(r"/[a-zA-Z0-9._/-]+", remote.path)
            and re.fullmatch(r"refs/heads/[a-zA-Z0-9._/-]+", profile["publish_ref"]),
            "isolated publication requires an exact HTTPS remote and branch ref")
    profile["qualification_policy"] = QUALIFIED_POLICY
    require(state.get("sbx_profile", digest(profile)) == digest(profile),
            "fixed sbx profile changed; start a new run")
    result = Runtime(str(Path(sbx).resolve()), Path(evidence), profile)
    result.qualify()
    return result


def seed(runtime, guest, store, sha, start=None):
    """Check out `sha` in an empty guest. With `start`, the guest also holds `start` and
    every commit up to `sha`, and HEAD is detached with no refs."""
    with tempfile.TemporaryDirectory(prefix="quasar-sbx-input-") as directory:
        root = Path(directory)
        bundle = root / "candidate.pack"
        if start is None:
            store.snapshot(sha, bundle)
            shallow, checkout = [sha], f"git reset --hard -q {sha}"
        else:
            shallow = store.history(start, sha, bundle)
            checkout = (f"git update-ref --no-deref HEAD {sha}; git reset --hard -q {sha}; "
                        'test -z "$(git for-each-ref)"')
        bundle.chmod(0o644)
        runtime.copy_in(guest, bundle, "/tmp/quasar-candidate.pack")
        for index, snapshot in enumerate(runtime.profile["private_snapshots"]):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(snapshot["archive"], flags), "rb") as stream:
                data = stream.read(TREE_LIMIT + 1)
            require(len(data) <= TREE_LIMIT and hashlib.sha256(data).hexdigest() == snapshot["sha256"],
                    "private snapshot exceeds the limit or changed")
            staged = root / f"private-{index}.tar"
            staged.write_bytes(data)
            staged.chmod(0o644)
            runtime.copy_in(guest, staged, f"/tmp/quasar-private-{index}.tar")
    code, output, _ = runtime.execute(guest, [*SHELL_PREFIX,
        'set -e; test -z "$(ls -A)"; git init -q --template=; '
        'git unpack-objects -q < /tmp/quasar-candidate.pack; '
        + "".join(f"printf '%s\\n' {commit} >> .git/shallow; " for commit in shallow)
        + f"{checkout}; git rev-parse HEAD"
    ], 30)
    require(code == 0 and output.strip() == sha.encode(), "guest did not check out the pinned candidate")


def start_guest(nebula, state, phase, tip, new_refs):
    runtime = open_runtime(state)
    store = Git(nebula.repo)
    guest = phase.get("sbx_guest")
    if guest:
        runtime.validate(guest)
        return
    guest = runtime.create()
    try:
        seed(runtime, guest, store, tip)
        store.update_many([(ref, sha, "0" * 40) for ref, sha in new_refs.items()])
    except (BoundaryError, OSError, core.QuasarError) as error:
        runtime.discard(guest["name"], error)
        raise
    phase.update(sbx_guest=guest, sbx_base=tip, sbx_candidate=tip, sbx_parent=tip)
    state["sbx_profile"] = digest(runtime.profile)


def new_denials(previous, current):
    return sorted(host for host, fingerprint in current.items() if previous.get(host) != fingerprint)


def verify(nebula, state, phase, head, setup, checks, proof_commands, timeout, *, proof_labels):
    require(proof_labels, "isolated proof requires proof_labels in the trusted phase plan")
    runtime = open_runtime(state)
    runtime.validate(phase["sbx_guest"])
    store = Git(nebula.repo)
    require(phase["sbx_candidate"] == store.sha(gitops.branch_ref(phase["branch"])) == head,
            "isolated candidate ref changed outside the transport")
    start = phase.get("start_sha")
    require(start is None or isinstance(start, str) and SHA.fullmatch(start),
            "recorded phase start is not a full commit id")
    environment = ["env", f"QUASAR_PHASE_START={start}"] if start else []
    guest = runtime.create()
    steps = [("setup", c) for c in setup] + checks + [("proof", c) for c in proof_commands]
    outcomes = []
    allowed_rows = {f"{label} pass".encode() for label in proof_labels}
    failed = []
    try:
        require(guest["id"] != phase["sbx_guest"]["id"]
                and guest["id"] != phase.get("sbx_verification", {}).get("guest")
                and guest["policy"] == phase["sbx_guest"]["policy"], "verifier identity or policy changed")
        seed(runtime, guest, store, head, start)
        proof_rows = {}
        denied = runtime.denial(guest)
        for kind, command in steps:
            code, output, _ = runtime.execute(guest, [*environment, *SHELL_PREFIX, command], min(timeout, 900))
            outcomes.append(code)
            current = runtime.denial(guest)
            for host in new_denials(denied, current):
                print(f"blocked HTTPS: {host}")
            denied = current
            if kind == "proof" and code == 0:
                rows = [line.decode("ascii") for line in output.splitlines() if line in allowed_rows]
                require(len(rows) <= core.PROOF_KEEP_LINES, "isolated proof exceeded its scenario limit")
                proof_rows[len(outcomes)] = rows
            if code:
                scope = kind if kind in ("setup", "proof") else "check"
                print(f"fail [{scope}] exit {code}: {command}")
                failed.append({"scope": scope, "command": command})
                break
        if not failed:
            code, output, _ = runtime.execute(guest, [
                *SHELL_PREFIX, 'git rev-parse HEAD && git status --porcelain --untracked-files=no'
            ], 30)
            if code or output.strip() != head.encode():
                failed.append({"scope": "proof", "command": "(changed tracked files)"})
            observed = {row.encode() for rows in proof_rows.values() for row in rows}
            missing = sorted(row.decode("ascii") for row in allowed_rows - observed)
            if missing:
                print("fail: isolated proof did not emit expected rows: " + ", ".join(missing))
                failed.append({"scope": "proof", "command": "(missing approved proof rows)"})
    except BaseException as error:
        runtime.discard(guest["name"], error)
        raise
    runtime.discard(guest["name"])
    if failed:
        return None, failed, None
    sections = ["# Proof: Isolated candidate", "", f"Commit: `{head}`", ""]
    for index, (kind, _) in enumerate(steps, 1):
        sections.extend([f"## `{kind} {index}`", "", "exit 0", "", "````text",
                         *proof_rows.get(index, []), "````", ""])
    evidence = {"sha": head, "guest": guest["id"], "policy": guest["policy"], "profile": state["sbx_profile"],
                "plan": digest([phase["nebula_hash"], phase["spec_hash"]]), "outcomes": outcomes}
    return "\n".join(sections), failed, evidence


def validate_evidence(nebula, state, phase, sha):
    require(sha == Git(nebula.repo).sha(gitops.branch_ref(phase["branch"])),
            "isolated candidate ref changed outside the transport")
    open_runtime(state).validate(phase["sbx_guest"])
    result = phase.get("sbx_verification", {})
    require(sha == phase.get("sbx_candidate") == result.get("sha")
            and result.get("profile") == state.get("sbx_profile")
            and result.get("policy") == phase.get("sbx_guest", {}).get("policy")
            and result.get("plan") == digest([nebula.nebula_hash(), phase["spec_hash"]])
            and result.get("proof") == phase.get("proof_hash")
            and result.get("guest") and result["guest"] != phase["sbx_guest"]["id"]
            and result.get("outcomes") and all(code == 0 for code in result["outcomes"]),
            "missing or stale isolated verification evidence")


def worker_operation(nebula, pid, operation, command=None):
    with nebula.lock():
        _, _, state, phase = nebula_store._running_phase(nebula, pid)
        require(nebula_store.run_runtime(state) == "sbx", "phase does not use the isolated coder")
        runtime = open_runtime(state)
        guest = phase["sbx_guest"]
        store = Git(nebula.repo)
        if operation == "guest_command":
            require(isinstance(command, str) and 0 < len(command) <= 16384 and "\0" not in command,
                    "invalid isolated command")
            denied = runtime.denial(guest)
            code, output, errors = runtime.execute(guest, [*SHELL_PREFIX, command], 90)
            return {"exit": code, "output": (output + errors)[:32768].decode("utf-8", "replace"),
                    "denied_https": new_denials(denied, runtime.denial(guest))}
        require(operation == "submit_candidate", "unsupported coder tool")
        code, patch, _ = runtime.execute(guest, [
            *SHELL_PREFIX, 'test ! -e .git/quasar-rebase-pending && test -z "$(git ls-files -u)" && '
                           'git -c core.hooksPath=/dev/null add -A && git diff --cached --binary --no-renames --no-ext-diff --no-textconv '
                           + phase["sbx_base"] + ' --'
        ], 30)
        require(code == 0, "guest could not export candidate patch")
        base = store.sha(gitops.branch_ref(nebula.branch))
        require(base == phase["sbx_base"],
                "integration advanced; resume quasar coder to prepare the new base")
        candidate = store.import_patch(base, patch)
        old = phase["sbx_candidate"]
        if base == phase["sbx_parent"] and store.diff(base, old) == store.diff(base, candidate):
            ledger.record(nebula.dir, {"event": "candidate-submitted", "phase": pid, "sha": old})
            return {"candidate": old}
        store.update(gitops.branch_ref(phase["branch"]), candidate, old)
        phase.update(sbx_candidate=candidate, sbx_parent=base)
        for key in ("checked_sha", "proof_hash", "approved_sha", "sbx_verification"):
            phase.pop(key, None)
        nebula.save_state(state)
        ledger.record(nebula.dir, {"event": "candidate-submitted", "phase": pid, "sha": candidate})
        return {"candidate": candidate}



def prepare_rebase(nebula, state, phase, runtime):
    """Move a live worker to the current integration while retaining its edits."""
    store = Git(nebula.repo)
    previous = phase["sbx_base"]
    base = store.sha(gitops.branch_ref(nebula.branch))
    if base == previous:
        return ""
    guest = phase["sbx_guest"]
    code, unresolved, _ = runtime.execute(guest, [
        *SHELL_PREFIX, 'if test -e .git/quasar-rebase-pending; then printf "pending\\n"; '
                       'else git ls-files -u; fi'
    ], 30)
    require(code == 0, "could not inspect the guest index before rebasing")
    if unresolved == b"pending\n":
        return (f"An interrupted rebase left a recovery tree in .git/quasar-rebase-pending at {previous}. "
                "Restore the original checkout and index from that tree, remove the pending marker "
                "after recovery, then resume quasar coder. Submission remains blocked.")
    if unresolved:
        return (f"The guest still has an unresolved rebase at {previous}. Integration has advanced "
                f"to {base}. Resolve and stage the existing conflicts, then end this turn without "
                "submitting. Resume quasar coder to apply the newer base.")
    destination = f"/tmp/quasar-rebase-{base}.pack"
    with tempfile.TemporaryDirectory(prefix="quasar-sbx-rebase-") as staging:
        pack = Path(staging) / "integration.pack"
        store.snapshot(base, pack)
        pack.chmod(0o644)
        runtime.copy_in(guest, pack, destination)
    script = (
        'set -e; test -z "$(git ls-files -u)"; git add -A; '
        f'git diff --cached --binary --no-ext-diff --no-textconv {previous} -- > .git/quasar-rebase.patch; '
        f'git unpack-objects -q < {destination}; '
        'saved_tree=$(git write-tree); printf "%s\\n" "$saved_tree" > .git/quasar-rebase-pending; '
        f"printf '%s\\n' {base} >> .git/shallow; git reset --hard -q {base}; "
        'if test -s .git/quasar-rebase.patch && ! git apply --3way --index .git/quasar-rebase.patch; then '
        'unmerged=$(git ls-files -u); if test -z "$unmerged"; then '
        f'git reset --hard -q {previous}; git read-tree --reset -u "$saved_tree"; '
        'rm .git/quasar-rebase-pending; exit 75; fi; '
        'printf "%s\\n" "Resolve the conflict or recover edits from .git/quasar-rebase.patch"; fi; '
        'git status --short; rm .git/quasar-rebase-pending'
    )
    code, output, errors = runtime.execute(guest, [*SHELL_PREFIX, script], 90)
    status = (output + errors)[:8192].decode("utf-8", "replace")
    if code == 75:
        return (f"Git could not apply the saved patch to {base} and left no conflict entries. "
                f"Restored all staged edits at {previous}. Inspect the diagnostics, repair the edits "
                "and resume quasar coder before submitting. Bounded Git diagnostics:\n" + status)
    require(code == 0, "could not prepare the current integration in the guest; inspect the recorded worker")
    phase["sbx_base"] = base
    nebula.save_state(state)
    return (f"Updated the guest checkout from {previous} to integration commit {base}. "
            "Resolve conflicts in the guest and stage resolved paths before submission. "
            "The saved patch is .git/quasar-rebase.patch. Bounded Git diagnostics:\n" + status)



def publish(nebula, state, sha, remote, ref):
    runtime = open_runtime(state)
    require(remote == runtime.profile["publish_remote"] and ref == runtime.profile["publish_ref"],
            "publication destination differs from the fixed operator profile")
    Git(nebula.repo).publish(sha, remote, ref)



def coder_turn(nebula, phase, prompt):
    from quasar_core.sbx_session import turn

    return turn(nebula, phase, prompt)
