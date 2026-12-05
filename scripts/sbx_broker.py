"""Privileged, deterministic operations for an isolated Quasar run."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit
import uuid

import quasar
from sbx_git import WORKSPACE
from sbx_runtime import HOST, SHA, BoundaryError, digest, require


MAX_TIMEOUT = 900
REQUEST_SECONDS = 120
LEASE_SECONDS = 30


def path_scope(url, method):
    require(type(url) is str and len(url) <= 512 and method in ("GET", "HEAD"),
            "access request must be for a bounded HTTPS read")
    parts = urlsplit(url)
    host = parts.hostname
    require(parts.scheme == "https" and parts.netloc == host and host and HOST.fullmatch(host)
            and not host.endswith((".local", ".internal", ".localhost"))
            and not re.fullmatch(r"[\d.]+", host)
            and not any(host == h or host.endswith("." + h) for h in ("openai.com", "chatgpt.com"))
            and not (parts.query or parts.fragment)
            and re.fullmatch(r"/(?:[a-zA-Z0-9_./-]+)?", parts.path or "/")
            and "//" not in parts.path and not set(parts.path.split("/")) & {".", ".."},
            "access destination is outside the supported HTTPS scope")
    return {"host": host, "path": parts.path or "/", "method": method}


def brief_output(output):
    # Guest text is available to the worker as inert output. Verification receipts
    # and PR proof use only process statuses, so injected lines cannot escape a fence
    # or send fixture credentials to the publication channel.
    return output.decode("utf-8", "replace").translate({n: None for n in range(32) if n not in (9, 10)})[:32768]


class Broker:
    def __init__(self, nebula, runtime, git, profile):
        self.nebula = nebula
        self.runtime = runtime
        self.git = git
        self.profile = profile

    def state(self):
        meta, phases, state = self.nebula.require_valid()
        require(state.get("coder_runtime", "sbx") == "sbx", "this run uses trusted mode")
        require(not state.get("base_sha") or state.get("coder_runtime") == "sbx",
                "this run predates isolated mode")
        profile = digest(self.profile)
        require(state.get("sbx_profile", profile) == profile, "operator profile changed during the run")
        state.update(coder_runtime="sbx", sbx_profile=profile)
        state.setdefault("sbx_run", uuid.uuid4().hex)
        return meta, phases, state

    def running(self, phase):
        meta, phases, state = self.state()
        require(phase in phases, "unknown isolated phase")
        item = state["phases"][phase]
        require(item["status"] == "running" and item["spec_hash"] == phases[phase]["hash"]
                and item["nebula_hash"] == self.nebula.nebula_hash(),
                "isolated phase is no longer running under its accepted plan")
        return meta, phases[phase], state, item

    def seed(self, guest, sha, private=False):
        with tempfile.TemporaryDirectory(prefix="quasar-seed-") as staging:
            bundle = Path(staging) / "candidate.tar"
            self.git.snapshot(sha, bundle)
            self.runtime.copy_in(guest, bundle, "/tmp/quasar-candidate.tar")
            for i, repo in enumerate(self.profile.get("private_snapshots", [])):
                if private:
                    source = Path(repo["archive"])
                    require(source.stat().st_size <= 8 * 1024 * 1024
                            and hashlib.sha256(source.read_bytes()).hexdigest() == repo["sha256"],
                            "private snapshot changed or exceeded its size limit")
                    self.runtime.copy_in(guest, source, f"/tmp/quasar-private-{i}.tar")
        result = self.runtime.execute(guest, ["sh", "-ec",
            'cd "$1"; test -z "$(ls -A)"; tar -xf /tmp/quasar-candidate.tar; '
            'rm /tmp/quasar-candidate.tar; git init -q --template=; git add -A; '
            'git -c user.name=Quasar -c user.email=quasar@localhost commit -q --allow-empty -m baseline',
            "quasar", WORKSPACE], 30)
        require(result[0] == 0, "guest could not initialize the candidate")

    def start_phase(self, phase):
        _, phases, state = self.state()
        require(phase in phases, "unknown isolated phase")
        item = state["phases"][phase]
        require(item["status"] in ("pending", "running")
                and all(state["phases"][d]["status"] == "passed" for d in phases[phase]["depends_on"]),
                "isolated phase is not ready")
        if "guest" in item:
            self.runtime.validate(item["guest"])
            require(item["spec_hash"] == phases[phase]["hash"]
                    and item["nebula_hash"] == self.nebula.nebula_hash(),
                    "isolated plan changed on resume")
            return self.worker_context(phase, phases[phase], state, item)
        if not state.get("base_sha"):
            base = self.git.sha(self.profile["base"])
        else:
            base = self.git.sha(quasar.branch_ref(self.nebula.branch))
        guest = self.runtime.create()
        branch = self.nebula.phase_branch(phase)
        try:
            self.seed(guest, base, private=True)
            refs = [(quasar.branch_ref(branch), base, "0" * 40)]
            if not state.get("base_sha"):
                refs.append((quasar.branch_ref(self.nebula.branch), base, "0" * 40))
            self.git.update_many(refs)
            if not state.get("base_sha"):
                state["base_sha"] = base
                state["base"] = self.profile["base"]
        except BoundaryError:
            self.runtime.destroy(guest["name"])
            raise
        item.update(status="running", branch=branch, guest=guest, base_sha=base, candidate=base,
                    spec_hash=phases[phase]["hash"], nebula_hash=self.nebula.nebula_hash())
        self.nebula.save_state(state)
        self.record("start", phase, spec_hash=item["spec_hash"], nebula_hash=item["nebula_hash"],
                    coder_runtime="sbx")
        return self.worker_context(phase, phases[phase], state, item)

    def worker_context(self, phase, plan, state, item):
        return {"phase": phase, "candidate": item["candidate"], "plan": plan["body"][:32768],
                "run": state["sbx_run"]}

    def record(self, event, phase, **values):
        quasar._ledger().record(self.nebula.dir, {"event": event, "phase": phase, **values})

    def worker_command(self, phase, command):
        _, _, _, item = self.running(phase)
        require(type(command) is str and 0 < len(command) <= 16384 and "\0" not in command,
                "invalid guest shell command")
        code, output, errors = self.runtime.execute(
            item["guest"], ["sh", "-c", 'cd "$1"; shift; exec sh -c "$1"', "quasar", WORKSPACE, command], 60)
        return {"exit": code, "output": brief_output(output + errors)}

    def submit(self, phase):
        _, _, state, item = self.running(phase)
        guest = item["guest"]
        code, patch, _ = self.runtime.execute(guest, ["sh", "-ec",
            'cd "$1"; git -c core.hooksPath=/dev/null add -A; '
            'git diff --cached --binary --no-renames --no-ext-diff --no-textconv HEAD --',
            "quasar", WORKSPACE], 30)
        require(code == 0, "guest could not export a candidate patch")
        original = item.get("candidate_base", item["base_sha"])
        integration = self.git.sha(quasar.branch_ref(self.nebula.branch))
        candidate = self.git.import_patch(integration, patch)
        require(candidate != integration, "isolated candidate did not change the base")
        old = item["candidate"]
        if self.git.diff(original, old) == self.git.diff(integration, candidate) and original == integration:
            return {"candidate": old}
        self.git.update(quasar.branch_ref(item["branch"]), candidate, old)
        item.update(candidate=candidate, candidate_base=integration)
        for key in ("checked_sha", "proof_hash", "approved_sha", "verification", "approval"):
            item.pop(key, None)
        self.nebula.save_state(state)
        return {"candidate": candidate}

    def commands(self, meta, plan):
        return ([("setup", c) for c in quasar.as_list(meta.get("setup"))]
                + [("check", c) for c in quasar.as_list(meta.get("checks")) + plan["checks"]]
                + [("proof", c) for c in plan["proof"]])

    def verify_candidate(self, phase, expected=None):
        meta, plan, state, item = self.running(phase)
        sha = item["candidate"]
        require(expected is None or expected == sha, "candidate changed before verification")
        require(self.git.sha(quasar.branch_ref(item["branch"])) == sha, "candidate ref changed")
        self.runtime.validate(item["guest"])
        verifier = self.runtime.create()
        used = state.setdefault("sbx_verifiers", [])
        require(verifier["id"] != item["guest"]["id"] and verifier["id"] not in used
                and verifier["policy"] == item["guest"]["policy"], "verifier identity or policy is invalid")
        # Persist consumption before the verifier runs any candidate command.
        used.append(verifier["id"])
        for key in ("checked_sha", "proof_hash", "approved_sha", "verification", "approval"):
            item.pop(key, None)
        self.nebula.save_state(state)
        commands = self.commands(meta, plan)
        timeout = min(MAX_TIMEOUT, int(meta.get("timeout", quasar.DEFAULT_TIMEOUT)))
        rows = []
        try:
            self.seed(verifier, sha, private=True)
            for step, (scope, command) in enumerate(commands, 1):
                code, _, _ = self.runtime.execute(verifier, [
                    "sh", "-c", 'cd "$1"; shift; exec sh -c "$1"', "quasar", WORKSPACE, command
                ], timeout)
                rows.append({"step": step, "scope": scope, "exit": code})
                if code:
                    self.record("check", phase, sha=sha, ok=False)
                    return {"ok": False, "outcomes": rows}
            code, status, _ = self.runtime.execute(verifier, [
                "sh", "-ec", 'cd "$1"; git status --porcelain --untracked-files=no',
                "quasar", WORKSPACE
            ], 30)
            require(code == 0 and not status, "verification changed tracked files")
        finally:
            self.runtime.destroy(verifier["name"])
        sections = [f"# Proof: {plan['title']}", "", f"Commit: `{sha}`", ""]
        for row in rows:
            sections.extend([f"## `{row['scope']} {row['step']}`", "",
                             f"exit {row['exit']}", "", "````text", "completed in verifier", "````", ""])
        proof = "\n".join(sections)
        self.nebula.proofs_dir.mkdir(mode=0o700, exist_ok=True)
        (self.nebula.proofs_dir / f"{phase}.md").write_text(proof)
        proof_hash = hashlib.sha256(proof.encode()).hexdigest()
        evidence = {"run": state["sbx_run"], "phase": phase, "sha": sha, "verifier": verifier["id"],
                    "policy": verifier["policy"], "plan": digest([item["nebula_hash"], item["spec_hash"], commands]),
                    "proof": proof_hash, "outcomes": rows}
        item.update(checked_sha=sha, proof_hash=proof_hash, verification=evidence)
        self.nebula.save_state(state)
        self.record("check", phase, sha=sha, ok=True, verification=digest(evidence))
        return {"ok": True, "evidence": evidence}

    def verification(self, meta, plan, state, item):
        sha = item["candidate"]
        evidence = item.get("verification")
        require(evidence and evidence["run"] == state["sbx_run"] and evidence["phase"] == plan["id"]
                and evidence["sha"] == sha == item.get("checked_sha")
                and evidence["policy"] == item["guest"]["policy"]
                and evidence["verifier"] in state["sbx_verifiers"]
                and evidence["plan"] == digest([item["nebula_hash"], item["spec_hash"], self.commands(meta, plan)])
                and evidence["proof"] == item.get("proof_hash")
                and all(row["exit"] == 0 for row in evidence["outcomes"]),
                "verification is missing or stale")
        quasar.verified_proof(self.nebula, plan["id"], item, sha)
        require(self.git.sha(quasar.branch_ref(item["branch"])) == sha, "candidate ref changed")
        return digest(evidence)

    def review_data(self, phase):
        meta, plan, state, item = self.running(phase)
        record = self.verification(meta, plan, state, item)
        sha = item["candidate"]
        base = item.get("candidate_base", item["base_sha"])
        proof = quasar.verified_proof(self.nebula, phase, item, sha)
        return {"candidate": sha, "verification": record, "spec": plan["body"][:32768],
                "title": plan["title"], "checks": plan["checks"], "proof": proof,
                "changes": self.git.changes(base, sha), "diff": self.git.diff(base, sha)}

    def review(self, phase, sha, record, verdict):
        meta, plan, state, item = self.running(phase)
        require(verdict in ("pass", "fail") and sha == item["candidate"]
                and record == self.verification(meta, plan, state, item), "review does not match verification")
        if verdict == "pass":
            item.update(approved_sha=sha, approval=record)
        else:
            item.pop("approved_sha", None)
            item.pop("approval", None)
        self.nebula.save_state(state)
        self.record("review", phase, sha=sha, verification=record, verdict=verdict)
        return {"review": verdict}

    def land(self, phase, sha):
        meta, plan, state, item = self.running(phase)
        verification = self.verification(meta, plan, state, item)
        require(item.get("approval") == verification and sha == item.get("approved_sha")
                and sha == item["candidate"], "independent approval is missing or stale")
        if plan["lands"]:
            ref = quasar.branch_ref(self.nebula.branch)
            base = self.git.sha(ref)
            if self.git.call("rev-list", "--parents", "-n", "1", sha).decode().split() != [sha, base]:
                self.record("land", phase, sha=sha, outcome="behind")
                return {"landed": False, "reason": "integration advanced"}
            self.git.update(ref, sha, base)
        item.update(status="passed", commit=sha, landed=plan["lands"])
        self.nebula.save_state(state)
        self.record("land", phase, sha=sha, outcome="landed" if plan["lands"] else "passed-no-land")
        return {"landed": True}

    def publication(self, sha, ref):
        meta, phases, state = self.state()
        require(ref == self.profile["publish_ref"] and SHA.fullmatch(sha)
                and sha == self.git.sha(quasar.branch_ref(self.nebula.branch)),
                "publication candidate or ref is unauthorized")
        require(phases and all(state["phases"][p]["status"] == "passed" for p in phases),
                "publication requires all phases to pass")
        for phase, plan in phases.items():
            item = state["phases"][phase]
            require(item.get("approval") == self.verification(meta, plan, state, item)
                    and item.get("commit") == item.get("approved_sha")
                    and item.get("nebula_hash") == self.nebula.nebula_hash(),
                    "publication requires current phase review and verification")
        require(state.get("sbx_final_approval") == self.final_identity(state),
                "independent final review is missing or stale")
        self.git.publish(sha)
        return {"published": sha}

    def final_identity(self, state):
        return digest([self.git.sha(quasar.branch_ref(self.nebula.branch)),
                       sorted((phase, item.get("approval")) for phase, item in state["phases"].items())])

    def final_data(self):
        _, phases, state = self.state()
        require(phases and all(state["phases"][p]["status"] == "passed" for p in phases),
                "final review requires passed phases")
        sha = self.git.sha(quasar.branch_ref(self.nebula.branch))
        return {"candidate": sha, "verification": self.final_identity(state),
                "diff": self.git.diff(state["base_sha"], sha)}

    def final_review(self, record, verdict):
        _, _, state = self.state()
        require(verdict in ("pass", "fail") and self.final_data()["verification"] == record,
                "final review no longer matches the integration")
        state["sbx_final_approval"] = record if verdict == "pass" else None
        self.nebula.save_state(state)
        return {"review": verdict}

    def request_access(self, phase, url, method):
        scope = path_scope(url, method)
        _, _, state, item = self.running(phase)
        guest = item["guest"]
        matches = [entry for entry in self.runtime.denial(guest)
                   if entry.get("title") == scope["host"] + ":443"]
        require(len(matches) == 1, "no unique runtime-observed denial for this destination")
        self.runtime.confirm_denial(guest, scope)
        denial_id = matches[0].get("id")
        require(type(denial_id) is str and denial_id, "runtime denial has no identity")
        requests = state.setdefault("sbx_access", {})
        requests = {k: v for k, v in requests.items() if v["expires"] > time.time()}
        require(len(requests) < 32 and all(v["denial"] != denial_id for v in requests.values()),
                "denial already has a pending request")
        nonce = uuid.uuid4().hex
        requests[nonce] = {**scope, "phase": phase, "guest": guest["id"], "run": state["sbx_run"],
                           "denial": denial_id, "expires": int(time.time()) + REQUEST_SECONDS}
        state["sbx_access"] = requests
        self.nebula.save_state(state)
        return {"request": nonce, "destination": scope["host"], "operation": method}

    def access_for_operator(self, nonce):
        _, _, state = self.state()
        request = state.get("sbx_access", {}).get(nonce)
        require(request and request["expires"] > time.time(), "access request expired or unknown")
        return request

    def approve_access(self, nonce, scope_digest):
        request = self.access_for_operator(nonce)
        _, _, state, item = self.running(request["phase"])
        guest = item["guest"]
        require(request["guest"] == guest["id"] and request["run"] == state["sbx_run"]
                and digest(request) == scope_digest
                and any(e.get("id") == request["denial"] and e.get("title") == request["host"] + ":443"
                        for e in self.runtime.denial(guest)), "access approval scope or denial changed")
        self.runtime.confirm_denial(guest, request)
        del state["sbx_access"][nonce]
        self.nebula.save_state(state)
        return self.runtime.retry_read(guest, request, LEASE_SECONDS)
