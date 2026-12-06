# Isolated Codex pilot

Use `QUASAR_CODER_RUNTIME=sbx` for a new isolated Quasar run on Apple silicon.
The pilot uses sbx 0.55.0, Codex 0.173.0 and the qualified Docker v3 shell
workload by immutable digest. Trusted mode remains the default and can be
selected explicitly with `QUASAR_CODER_RUNTIME=trusted`. Quasar records the mode
at first start and requires a new run to switch modes.

The existing macOS account runs the host scheduler and uses its existing
Codex sign-in. The scheduler and operator are trusted to manage the sandbox,
review candidate evidence and publish reviewed commits. The coder model's
tools can act only in its assigned guest. The harness uses a temporary Codex
configuration, checks the actual MCP tool inventory, and tests host read,
write and network permissions before making the coder turn available.
Project configuration stays in the guest. Guest output is untrusted and
cannot authorize host commands, wider access or publication.

Set `QUASAR_SBX_EVIDENCE` to the directory containing the operator-installed
`preflight.json` and `QUASAR_SBX_PROFILE` to an operator-owned JSON file outside
the checkout. The latter has these fields.

| Field | Value |
| --- | --- |
| `https` | Exact HTTPS hosts, such as `pypi.org` and `files.pythonhosted.org` |
| `private_snapshots` | Array of pinned archives with an absolute `archive` path, source `commit` SHA and `sha256` archive digest |
| `publish_remote` | Authorized HTTPS push URL |
| `publish_ref` | Exact destination branch ref, such as `refs/heads/quasar/trial` |

Use the host read identity to stage private snapshots. Each approved archive
is copied to `/tmp/quasar-private-N.tar` inside the guest. Use the host Git credential helper for the scheduler's push identity.
Publication uses the usual Git configuration, including global and system
helpers. Candidate transfer and
inspection use separate restricted Git settings. The guest receives neither
the host configuration nor its credentials.

The fixed profile is enforced outside the guest and may permit registries and
approved public HTTPS. Quasar reports blocked destinations without paths or
query strings. Apply profile changes by starting a new run. The broker checks
preflight compatibility, guest identity, configured mounts and effective
policy before using the guest. It fails closed if the guest is missing or the
runtime or policy changes. Docker Sandboxes stops a guest after about 30 seconds
without a command; the broker starts it again with one no-op command only while
its id and configuration still match, and checks its policy before use. A
transport failure or drift removes the guest, so it is never resumed. Every
removal on an error path goes through `Runtime.discard(name, error)`, which is
given the error being handled. A failed removal is attached as a note to that
error and never reported in its place; Quasar prints the note after the error, so
you learn the guest may still exist.
When an `sbx` command fails, Quasar prints sbx's own error after its reason, as
`<reason> (sbx: <sbx error>)`. A Docker Hub pull rate limit is reported as
"Docker Hub pull rate limit reached; wait and retry": wait for the limit to
reset before starting or checking the phase again.
When the broker refuses one of the coder's tool calls, the model is told
`Broker operation blocked: <reason>` for an isolation failure, whose reason is
fixed text from Quasar's code (for example "integration advanced; resume quasar
coder to prepare the new base"), and only `Broker operation blocked.` for any
other error. It never sees sbx's error, notes or host paths. The full cause goes
to the operator: each refusal is a `broker-blocked` event in the nebula's
`ledger.jsonl`, and `quasar coder` prints the turn's refusals after the model's
messages as `broker blocked <tool>: <cause>`, even when the turn fails.
A command that reaches its own time limit inside the guest is reported as exit
124 or 137.
Each Quasar process resolves the digest-pinned kit from the registry at most
once and checks it against the preflight receipt; the receipt, sbx version,
guest identity and policy are checked on every use.

Use ordinary Quasar commands from the host:

```sh
quasar start RUN PHASE
quasar coder RUN PHASE
quasar check RUN PHASE
quasar candidate RUN PHASE
quasar review RUN PHASE EXACT_SHA pass --report PHASE_REVIEW
quasar land RUN PHASE EXACT_SHA
```

Use `quasar coder RUN PHASE --guidance '…'` again to resume for fixes. If the
integration advances, Quasar transfers the exact current base into the worker
guest and reapplies the worker's saved patch with Git's three-way merge. The
coder receives the conflict diagnostics and stages resolved paths before
submission. Host import
bounds the patch, uses an alternate Git index and rejects unsafe paths,
symlinks and gitlinks. Candidate code has no host phase worktree. Review the
bounded output of `quasar candidate` and use `quasar check` for any executable
phase verification. Use `quasar candidate RUN PHASE --source PATH` to read a
file from the checked commit, including source from a passed throwaway phase. Each check uses a fresh guest, and every SHA change requires
fresh verification and review. The fresh verifier receives the exact commit as
a shallow Git checkout, together with the commit the phase started from and every
commit between them, with HEAD detached and no refs. Every verifier command runs
with `QUASAR_PHASE_START` set to that start commit, which the host computes and
records; a recheck of a passed phase reuses the recorded start. Each isolated phase declares its expected scenario
names in a nonempty `proof_labels` list in the trusted phase frontmatter. Its
proof commands must exit zero and emit one `scenario-label pass` row for each
declared name. Quasar retains the matching bounded rows and records exit
status independently.

To migrate an existing phase, add a label such as
`proof_labels: [fixture-check]`. Make the proof command print
`fixture-check pass` only when its evidence check succeeds. Have the scheduler
accept the revised plan with `quasar start RUN PHASE`, then run `quasar check`
again. Trusted checks keep their existing proof format.

For a single integration push, obtain the bounded final diff using
`quasar candidate RUN -`. Record the final reviewer verdict on its exact SHA
with `quasar review RUN - EXACT_SHA pass --report FINAL_REVIEW`. Generate
`quasar summary RUN` and inspect the pull request body and proof before
publishing. Then run `quasar publish RUN EXACT_SHA APPROVED_HTTPS_REMOTE APPROVED_REF`.
Create the pull request in the approved remote repository using the approved
ref's branch name as its head. Quasar
validates the final approval, current refs and phase verification evidence
before pushing the explicit SHA-to-ref refspec. The push disables tag following
and submodule pushes and rejects URL aliases, HTTP overrides and extra push
options in the effective host configuration. Scoped credential helpers retain
Git's normal ordering and matching rules.

The pilot leaves coder guests available for resume. After a run, look up its
recorded guest names in `quasar status RUN --json` and remove only those
guests from the host. The pilot protects against direct coder host tooling and
ordinary candidate execution. A vulnerability in Docker Sandboxes, the
hypervisor or the host can still breach the VM boundary. Keep the runtime
patched and requalify changes to the pinned toolchain.
