# Isolated Codex pilot

Set `QUASAR_CODER_RUNTIME=sbx` to run a new Quasar run with local Docker
Sandboxes on Apple silicon. The pilot pins sbx 0.55.0, Codex 0.173.0 and
the reviewed Docker v3 shell workload. Set `QUASAR_CODER_RUNTIME=trusted`
or leave the variable unset for a new trusted run. The broker records the
mode when it starts the first phase, and subsequent commands use that mode.
Start a new run to switch modes.

## Operator deployment

Use three distinct non-root macOS accounts for broker, scheduler and
independent review. Install the reviewed Quasar scripts and tools in locations
the scheduler and reviewer accounts cannot modify. Use a broker-owned repo,
mode-0700 `QUASAR_HOME`, and a mode-0600 profile. Import the approved phase
plan into that Quasar home before serving the run. Set
`QUASAR_SBX_EVIDENCE` to the operator directory holding the installed,
broker-owned `preflight.json` for the qualified runtime. Use existing host
Codex sign-in in the scheduler and reviewer account, with owner-only
`auth.json` access. The model harness reads that host sign-in through a
temporary reference. The guest receives only the pinned shell kit and input
snapshots.

The profile is a JSON object with these fields.

| Field | Value |
| --- | --- |
| `repo` and `nebula` | Canonical path to the broker-owned repo and the run name |
| `base` | Approved local base ref, such as `refs/heads/main` |
| `https` | Exact HTTPS hosts, such as `pypi.org` and `files.pythonhosted.org` |
| `qualification_policy` | Policy digest from the installed preflight receipt |
| `private_snapshots` | Array of broker-owned pinned archives with `archive` canonical path, `commit` SHA and `sha256` archive digest |
| `remote` and `publish_ref` | Authorized HTTPS push URL and exact destination ref |
| `scheduler_uid` and `reviewer_uid` | Numeric principals, distinct from the broker UID |
| `socket` | Canonical socket path under an operator-owned directory traversable by the clients |
| `sbx` | Canonical path to the qualified sbx binary |

The operator stages private snapshots using a host-side read identity and
pins each archive to its source commit. The broker checks the digest and
copies it to `/tmp/quasar-private-N.tar` inside each authorized guest,
where the model can unpack it as needed. Configure publishing credentials
for the broker-owned Git repo using a host credential helper and a
least-privilege push identity limited to the test remote and ref. The
broker never copies that configuration or those credentials to the guest.

Start the broker in the broker account using the installed script.

```sh
python3 /path/to/quasar/scripts/quasar.py sbx-broker --profile /path/to/profile.json
```

In the scheduler account, set `QUASAR_SBX_SOCKET` to the profile's socket
and start the dedicated session. Pass the operator's task in `--prompt`.

```sh
python3 /path/to/quasar/scripts/sbx_session.py session scheduler RUN --prompt 'Run the first ready phase.'
```

The session exposes status and typed broker operations. Starting or resuming a
phase opens a guest-only worker session using host authentication. Use
`resume_phase` for review fixes or rebases. The worker can inspect, edit and run
commands in the same guest, then submit its patch. The broker applies a validated
patch to the current integration base. If it conflicts, the broker rejects the
submission and keeps the guest for repair. Each changed commit needs fresh
verification and a separate independent review. Direct `quasar check` with the
socket configured selects the current candidate in the broker. The same
verification operation is available to the independent reviewer.

Launch an independent review session with the same script under the reviewer
account using `session reviewer`. Its `review_data` operation returns a bounded
diff, accepted plan and observed verification record, and its `review`
operation records a verdict for that exact candidate and record. Use
`final_data` and `final_review` to review the integration commit. The
scheduler's publication operation requires all phase approvals and the
independent final approval. Only the broker pushes to the configured remote.

`sbx-call RUN operator access_details --arguments '{"nonce":"…"}'` displays the
observed denial and exact proposed operation, destination and expiry in the
operator account. Submit the displayed scope digest with
`sbx-call RUN operator approve_access --arguments '{"nonce":"…","scope_digest":"…"}'`
to authorize the same guest's bounded HTTPS retry. The response, if any, lands
in that guest at `/tmp/quasar-access-response`. Restarting the client does not
renew a request. The broker revokes the short exception on completion or
expiry and stops the guest if it cannot confirm revocation.

## Boundary

The broker validates OS peer identity, applies operator-side network policy,
and records observed process status independently of guest text. Restricted
Codex starts without inherited MCP configuration, hooks, shell or web
search, inventories its MCP tools and tests its host read, write and network
permissions before use. The operator owns the broker checkout, its state
and credentials. Candidate Git content is imported through a bounded patch
against an alternate index, without a host checkout. This pilot rejects
symlinks, gitlinks and paths that would collide on macOS.

The pilot leaves coder guests available for resume. Stop and remove pilot
guests from the broker account after the run. The broker refuses to replace
a lost guest or fall back to host execution. Each verification uses separate
guest state. Guest output is untrusted data and does not enter verification
or publication decisions. A compromised host, Docker runtime or hypervisor
can breach the VM boundary. Keep the pinned deployment patched and requalify
upgrades before using them. The pilot is limited to operator-configured local
guests and disposable repo refs.
