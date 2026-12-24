# Quasar Studio

Quasar Studio is a small web application for reading and steering nebulas from your own machine.
Quasar owns plans, approvals, reviews, evidence and runs. Rex owns the terminal processes. Studio
owns navigation, presentation and its own preferences.

## What owns what

Functions are in `scripts/quasar_core/`.

| What | Owner | May Studio call it? |
| --- | --- | --- |
| Reading a spec | `nebula_store.Nebula.load_spec` and `fingerprint`; `review_doc.nebula_page` for the sections | Yes |
| Reading run state | `nebula_store.Nebula.load_state` and `synced_state`; `ledger.read_ledger` for the history; `scheduler.next_actions` for what comes next | Yes, to read. Studio never writes `state.json` or `ledger.jsonl` itself |
| Comments | `view.load_comments`, `add_comment`, `add_reply`, `set_resolved` and `send_comments`; `quasar.py comments` for the agent | Yes, the functions. Snapshots read `comments.json` themselves, because `load_comments` takes the nebula's lock, which creates a file |
| Approval | `nebula_store.approve_nebula(neb, seen)`, which saves it in `state.json` and refuses a spec that changed since `seen` | Yes, and nothing else with it (see below) |
| Starting a run | The `quasar:run` skill, in the person's agent session | Not directly. As a separate act of the person, Studio may queue the `approved` event with `view.record_approval` while `view.listening` is true; otherwise it shows the command to type |
| Creating a session | Rex: `rex api call session.create` with an idempotency key | Yes, on the machine Studio runs on |
| Opening a session | The Rex app, through a session link the person copied from it, or `rex -C <client> do session.select` | Yes, both. Studio never composes a link |
| Recording a decision | Nobody: quasar has no store for one. The person tells the planner, which edits the spec | Unsupported |
| Editing a lesson | The `quasar:dream` skill, which edits the lessons file | Unsupported. Studio only reads it, with `lessons.parse` |
| Typing into a terminal | The person, in Rex | Unsupported. Studio never calls `rex send` or `rex send-key` |

**Studio's approval must not queue the `approved` event.** On the page `quasar view` opens, Approve
calls `approve_nebula` and then `view.record_approval`, which queues that event. An agent waiting in
`quasar view <name> --wait` is then told to start the `quasar:run` skill at once. In Studio approving
and starting are two acts, so approving calls `approve_nebula` only.

## Versions of a plan

Studio keeps each version of a spec it sees, named by the approval fingerprint, in
`$QUASAR_HOME/studio/revisions/<project>/<nebula>/`. A version holds the sections of
`review_doc.nebula_page` that are the spec: those that record a run have `spec` False there and are
left out, so a run never looks like an edit. A generated section, "Phase facts", has the base,
each phase's dependencies and whether it lands, and every setting in the frontmatter that no other
section shows. A version stored before those settings were part of it is compared without the facts.
Changes compares with the version last marked as
reviewed, or with the first one stored while none is.

`comments.json` stays quasar's own. A comment made in Studio has one more field, `revision`: the
version it was made on.

## Runs and evidence

Starting a run hands it to the agent that waits in `quasar view <name> --wait`. Studio saves the
handover in `runs.json`, one for each approved version, before it queues the event, so that asking
again, reloading or restarting Studio queues nothing more. Without a waiting agent nothing is
written, and the person gets the command. Only a started phase counts as running. After 3 minutes
without one the person can hand the run over again.

Evidence is read from `ledger.jsonl`, `reviews/`, `defects/` and `proofs/`, and never written.

- A proof belongs to the check that recorded its SHA-256. One that no longer matches is missing.
- The ledger's verdict wins over a report that is missing, unreadable or says something else.
- A criterion has a result only when the review numbered it (`D1`). Other lines are shown as not
  linked to one.
- A review of an earlier commit, or of an earlier version of the phase's spec, is marked as that. An
  approval that `land` carried over to a rebased commit isn't outdated.
- The output of a failed check isn't kept, so only the commands that failed are shown.

## Dream

Dream shows the project's lessons file and the findings that reviews repeated. It is read when the
screen opens and on Refresh, and nothing in it is matched by likeness.

- A review or defect report that an entry's `why:` line names is an exact source. A failed review of
  a nebula that the entry has only seen is a possible one, and is never counted.
- Within one phase, a failed `D1` is the same finding in every review of one version of the phase's
  spec. Anything else is the same only when its text is, without the `Catch:` part. A finding of two
  or more reviews is listed unless an entry of the lessons file names all of them.
- "Rejected in review" is a failed review, "Reverted after landing" a commit that reverts the work, and
  "Changed later" a later commit to the same files, which is no proof of a bug. Git is asked only for
  a finding that is opened, for 15 seconds at most.
- A draft of an experiment is a text in `$QUASAR_HOME/studio/drafts/`. The person copies it to a
  planning conversation. Studio sends it nowhere and starts nothing.

## Compatibility

Checked with Rex 1.0.1 (API revision 31) on macOS and quasar 2.31.0. "Tested" means the command in
the row was run for this table. Everything else is "proposed", including what only help text or a
schema says.

| Capability | Status | Command or source |
| --- | --- | --- |
| Listing sessions | tested | `rex --autostart=false ls --json` |
| Inspecting one session | tested | `rex --autostart=false session inspect <session id> --json` |
| Hosts | tested, with no host saved besides home | `rex --autostart=false hosts --json` and `rex --autostart=false hosts check --json` |
| Creating with an idempotency key | tested | `rex api call session.create '<json>'`, by `python3 tests/studio_rex_live.py`. A repeated key was seen to return the first answer shortly after; how long Rex keeps it isn't stated |
| A session outliving Studio, and a shell after the agent ends | tested | `python3 tests/studio_rex_live.py` |
| Reading a terminal's process | tested | `rex --autostart=false block call -b <block id> process` |
| Finding a block's session | tested | `rex --autostart=false block inspect <block id> --json` |
| Showing a session in the Mac app | proposed | `rex -C <client> do session.select session_id=<id>`; needs Remote Control turned on in the app |
| Copy Session Link | proposed | The app's session menu. The form of a link after `rex://session` is undocumented |
| Session links on iPhone | proposed | Rex's changelog, not checked here: a link opens the session on any host saved on the device |
| `REX_BLOCK` | tested | Rex sets it in its terminals. `quasar dir <name>` records it in a new nebula's `origin.json`: `python3 tests/run.py test_quasar.NebulaDirTests` |
| The approval fingerprint | tested, in a temporary `QUASAR_HOME` | `python3 tests/run.py test_studio_fixture.OwnerTests.test_approval_fingerprint` |
| Comments | tested, in a temporary `QUASAR_HOME` | `python3 tests/run.py test_studio_fixture.OwnerTests.test_comments` |
| `quasar view --wait` | proposed | `view.wait_for_events` and `view.format_events` |

The samples in `tests/fixtures/studio/rex/` have invented values. "Observed shape" means the key
names and value types are those the command printed; "from schema" means they come from
`rex api describe`, and no command printed them.

- `ls.json`: observed shape.
- `session-inspect.json`: observed shape.
- `whoami.json`: observed shape, as printed without the `REX_*` variables. In a Rex terminal it also
  has `session_id`, `window_id` and `block_id`.
- `hosts.json`: observed shape. `hosts` and `warnings` were empty, so what an entry holds is unknown.
- `hosts-check.json`: observed shape. `hosts` was empty, so what an entry holds is unknown.
- `client-ls.json`: observed shape.
- `session-create.json`: observed shape.
- `block-process.json`: observed shape. `foreground` and `child` can be null and `cwd` missing.
- `block-inspect.json`: observed shape, with `session_id` at the top level. `owner` is missing for a
  terminal nobody has opened yet.

## Unavailable states

Studio shows what it could not read, and never fills the gap. None of these states ends work or
removes a link.

| State | What Studio shows |
| --- | --- |
| Rex is missing | "Rex isn't installed", and New nebula can't start a session. Plans, comments, approval and evidence still work |
| Rex's server is unreachable | "Rex isn't answering", naming Studio's machine. Linked sessions stay listed, with their state unknown. Studio doesn't start the server to find out |
| A session is gone | "No longer exists", with the choice to link another. The nebula and its history are unaffected |
| A host is offline | The host by its label, marked offline with the reason. Its sessions are neither reported gone nor replaced by new ones |
| A spec can't be read | The last version that could be read, marked stale with the time and the reason. With no earlier version, that the spec can't be read and why. It can't be approved in either case |
