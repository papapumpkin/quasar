# Quasar Studio

Quasar Studio is a small web application for reading and steering nebulas from your own machine.
Quasar owns plans, approvals, reviews, evidence and runs. Rex owns the terminal processes. Studio
owns navigation, presentation and its own preferences.

Studio is a companion window, not a terminal. You talk to Claude Code or Codex in Rex, or in any other
terminal, and Studio shows the plan beside it. Closing, stopping or removing Studio ends no session
and no run, and quasar works the same without it.

The commands in this document that begin with `quasar.py` are run by a test, in the order they are
shown, except `view <name> --wait`, which waits for a person: the test only checks that quasar accepts
it. Commands of other programs are marked as not run here.

## Start

`quasar.py` is `scripts/quasar.py` of the plugin. It needs Python 3 and Git, and a session in Rex needs
Rex. In the folder of a repository, start Studio and add that repository:

```sh
quasar.py studio start            # starts the server, and opens a signed-in page
quasar.py studio add              # shows this repository's nebulas
quasar.py studio projects         # the projects shown, each with its ID
quasar.py studio status           # does it run, and where?
```

The server goes on in the background, on port 47800 unless you choose another, until you stop it.
Starting it again only opens the page. After the machine restarts, start it again.

**Plan something new.** *New nebula* starts Claude Code or Codex in a new Rex session of the project.
Describe the work there. When the agent creates the nebula, Studio links it to that session and
opens the plan.

**Link a session you have.** *New nebula*, then *Attach existing session*, lists the sessions Rex has.
A nebula planned in another terminal is shown too. Its session panel offers the session it was planned
in when Rex knows it, and *Choose a session* otherwise.

**Get back to the terminal with one tap.** In Rex, open the session's menu and choose *Copy Session
Link*. Paste it in the session panel in Studio, once for each session. *Open in Rex* then opens that
session on the device you are on.

**Approve, then start.** *Approve plan* starts nothing. To run an approved plan, press *Start the run*
or start it in the terminal. Studio can hand the run over only to an agent that waits for it. The
review page has to be open for that:

```sh
quasar.py view <name> --no-open   # serves the review page of a nebula, and prints its address
quasar.py view <name> --wait      # what the agent runs to wait for comments or an approval
```

Without a waiting agent Studio shows the command to paste in the session.

## Remote access

Studio listens on `127.0.0.1` only. Nothing on your network can reach it, and that shouldn't change:
don't forward its port on a router, and don't publish it with a tunnel that anybody can open. To reach
it from another device, put an HTTPS proxy in front of it on a private network that you already run,
such as Tailscale. This command is another program's and is not run here:

```text
tailscale serve --bg 47800        # not run here; "tailscale funnel" would make it public, so don't use that
```

Then tell Studio the address the proxy serves it at, `https://` and the name, with nothing after it:

```sh
quasar.py studio origin <origin>  # such as https://laptop.example.net
quasar.py studio link             # one link for this machine, one for that address
```

The proxy must pass the `Host` header on unchanged, because Studio answers only its own addresses.
Every browser signs in for itself, so being on the private network isn't enough to read anything.
`quasar.py studio origin --clear` takes the address back.

## Phone

There are two ways. Neither was run here, because no phone can be reached from the machine the tests
run on.

1. **Through the private network.** Set up Remote access. Run `quasar.py studio link` on the machine,
   and open the link for the `https://` address on the phone. It works once and for 10 minutes, so
   make a new one for each device. The phone then stays signed in.
2. **Through the Rex app.** Its changelog says that tapping a localhost link in a terminal forwards the
   port and opens the page in the app. In a session on Studio's machine, run
   `quasar.py studio link` and tap the link for `127.0.0.1`. Studio refuses the page if the app gives
   it another port, because it answers only its own address.

On a phone, *Runs* lists the nebulas. A nebula's session panel has *Open in Rex*, which needs the Rex
app with the session's host saved in it, and the link you pasted once. The conversation goes on in
the same session: Studio never makes a new one for it. It works while the machine is awake and online.

## Security

- **Who gets in.** A browser signs in with a link that works once, within 10 minutes. It stays signed
  in until 30 days pass without a visit. Studio keeps only hashes of codes and sign-ins.
- **What is refused.** A request for another host name, or from a page of another origin, gets 403.
  One without a valid sign-in gets 401.
- **What a signed-in browser can do.** Read the plans, reviews and evidence of the projects you added,
  comment, approve, hand an approved run to a waiting agent, and create or attach sessions. It can't
  type into a terminal, end a session, or give Studio a command or a path.
- **What Studio trusts.** Browsers send cookies of `127.0.0.1` to every port, so another local server
  you open in the same browser could use Studio's. Open only local servers you trust. When Studio
  opens the browser itself, the link is briefly visible to other accounts on the machine; with
  `--no-open` it is printed instead.
- **Files.** Studio's own are in `$QUASAR_HOME/studio/` (`~/.quasar/studio/`), readable only by you.

To sign out every browser and void the links nobody used yet, for example after losing a phone:

```sh
quasar.py studio sign-out
quasar.py studio link             # and sign this browser in again
```

## Recovery

| What happened | What to do |
| --- | --- |
| A browser is signed out, or a link was used or is too old | `quasar.py studio link` on the machine Studio runs on, and open the new link |
| "port 47800 is in use by another program" | Start it on another port, as below. It is remembered. A proxy needs the new port too |
| The page says "Not current" or doesn't load | Studio isn't answering. Look at `quasar.py studio status` and start it again. The page goes on by itself |
| A session is "No longer exists" | It ended in Rex. The nebula and its history are unaffected. *Link another session*, or go on in any terminal |
| "Host offline" or "Rex isn't answering" | Nothing is lost. Studio keeps asking, and shows the session again when it answers |
| A start is "Not known if created" | Look in Rex. If the session is there, link it. Studio never creates it a second time |
| A plan is "Not current since" a time | Its files can't be read, or are half written. The last version stays on the page and can't be approved. Correct the file the message names |
| "The plan changed since you read it" | Nothing was approved. Read what changed, then approve the new version |
| A run was handed over and no phase started | After 3 minutes *Hand over again* is offered. Or run the command in the session |

```sh
quasar.py studio stop
quasar.py studio start --port 47900
```

Quasar's own commands work whether Studio runs or not:

```sh
quasar.py status <name>
```

`$QUASAR_HOME/studio/studio.log` has a line for each request, without addresses, codes or content.

## Remove

```sh
quasar.py studio remove <project>   # stops showing one project; its nebulas stay
quasar.py studio origin --clear     # forgets the outside address
quasar.py studio uninstall          # lists what Studio's folder holds, and removes nothing
quasar.py studio uninstall --yes    # stops Studio and deletes that folder
```

Nothing else is deleted: nebulas, their comments and history, and the sessions in Rex stay. A proxy
is another program's, so stop it there. This is not run here:

```text
tailscale serve reset             # not run here; it removes everything this machine serves that way
```

## Limitations

- Studio isn't a terminal and doesn't show one. Rex can't show a web page either, so on a desktop the
  two are windows side by side. *Open companion window* makes a narrow one.
- It shows the nebulas on its own machine only. A session on another host can be attached, but
  not created, and its files aren't seen.
- *Open in Rex* needs the link you copy from Rex, because the form of such links isn't documented.
  Whether the app opened the right session is between the browser and Rex. Studio can't tell.
- *Show in Rex on this Mac* works only with Remote Control turned on in the Rex app.
- A question an agent asks in the terminal is answered there. Studio only leads to it.
- Studio asks its server every two seconds. It sends no notifications.
- With a Git older than 2.43, Dream says "Git couldn't tell" where a newer one tells that the branch
  the work was meant for is missing.
- Nothing was checked on an iPhone. See Acceptance.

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

Checked with Rex 1.0.1 (API revision 31) on macOS. The rows were tested while Studio was being built,
when quasar was at 2.31.0. The run in Acceptance used the same Rex and quasar 2.32.0, the first version
with Studio. In the real Rex it asked for the hosts, and created, listed and inspected a session and read
its process. The other rows about Rex weren't tried again. "Tested" means the command in the row was run for this table. Everything else is "proposed", including what only help text or a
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

Git isn't asked for plans, comments, approval or runs, because Studio stored where the repository is
when it was added. So they work also while Git hangs, or when the `.git` folder is there but damaged.
An opened finding in Dream asks Git for 15 seconds at most, and `quasar.py studio add` for 20. No request
and no round of the server's background loops waits longer than 20 seconds for Git.

## Acceptance

Tested on 2026-12-24: commit `c663b2f7224427aaa1d61db3a3a7b433e1f63e33`,
after which only documentation changed, with quasar 2.32.0, Rex 1.0.1 (API revision 31), Chrome 159 and
Python 3.15 on macOS, by `python3 tests/studio_accept.py`. Everything ran in temporary repositories.
"Simulated" means that something stood in for Rex, an agent, a reviewer or a host.

| Scenario | Result | What was seen |
| --- | --- | --- |
| A1 New nebula, and attaching | simulated | A double click made one session. Attaching one twice kept it and created nothing. A fake Rex answered |
| A2 A first plan | simulated | A script wrote the plan in place of an agent. Its link to the session came from a fake Rex |
| | pass | Studio showed the draft, with both of its rules, 3 seconds after it was written |
| A3 The rules are clarified | simulated | A script made the edit |
| | pass | Changes showed both rules replaced. The plan kept neither old one, and has a check for three attempts |
| A4 An outdated approval | simulated | A script changed the plan while the page was open |
| | pass | Approving the old version was refused, the difference was shown, and the comment kept its version |
| A5 Approve, then start | pass | Approving queued no event and wrote no history |
| | simulated | A script waited in place of an agent and was told to run once, though the request was repeated |
| A6 A failed review beside passed checks | simulated | With a scripted coder and reviewer: expected 3, observed 4, then a corrected commit. The first review stayed readable |
| A7 Back to the same session | simulated | While a host of the fake Rex was offline, its session was shown as that, not as gone |
| | pass | In the real Rex, the same session, terminal and process after a refresh, a closed page and a restart of Studio |
| | blocked | On a phone: no iPhone can be reached from the test machine. The steps are below |
| A8 Dream | pass | Every source opened the review it names. A draft started nothing |
| A9 Sizes, keyboard, hostile input | pass | Nothing cut off or covered at 1440, 390 and 320 px, markup shown as text, another origin refused |
| A10 Studio stopped and removed | pass | In the real Rex, a job went on through stop, start and `uninstall --yes`. The nebula was unchanged |

No agent was started: Claude Code and Codex were not run by these checks, and neither was the Rex app
or a proxy.

**A7 on a phone, by hand.** You need an iPhone with the Rex app, a host saved in it that is Studio's
machine, and Remote access set up as above.

1. On the computer, start a nebula with *New nebula*, say something to the agent, and note the session ID
   that the session panel shows. Copy the session's link in Rex and save it in the panel.
2. Run `quasar.py studio link`, open the link for the `https://` address on the phone, and close
   Studio's page on the computer.
3. On the phone, open *Runs* and choose the nebula. Open its session panel. It should show the same
   session ID and *Live*.
4. Tap *Open in Rex*. The same conversation should be there, with what you said in step 1, and no new
   session in the list of Rex. Say something more.
5. Go back to the browser. The same nebula should still be open, and a change the agent makes to the plan
   should appear within a few seconds.
6. Turn on the phone's flight mode, or put the computer to sleep. The page should say "Not current" with
   the time of what it shows. Undo that. It should become current by itself.
7. For the second way in Phone, run `quasar.py studio link` in a session in the Rex app and tap the
   `127.0.0.1` link. Note whether Studio opens or refuses the address.
