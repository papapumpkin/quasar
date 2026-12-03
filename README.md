<div align="center">
<pre>
                      .·::··::··::·.                    .·::··::··::·.
                  .::··::::::::::::··::.            .::··::::::::::::··::.
              .::··::::.    ··::||::··  ··::    ::··  ··::||::··    .::::··::.
           .::··:::.   ..··::::\||/::··    ··::··    ··::\||/::::··..   .:::··::.
        .::··:::.  ..··::::..   \||/  ..::··  ··::..  \||/   ..::::··..  .:::··::.
      .::··::. ..··::::..  ··::. \|/ .::··::····::··::. \|/ .::··  ..::::··.. .::··::.
    .::··::. .··::::. .··::.. ·:. | .:·::··:.  .::··::·. | .:· ..::··. .::::··. .::··::.
   .::·::. .··:::.  ··::.. ··::. | .::··  ::··::  ··::. | .::·· ..::··  .:::··. .::·::.
  .::·::. .··:::.  ··::. .··::.. | ..::··. .::··. .::··.. | ..::··. .::··  .:::··. .::·::.
  ::·::. .··:::.  ··::..··::. .  | . .::··:..::··:..::··. | . .::··..::··  .:::··. .::·::
  :·::..··:::.  ··::..··::..··:. | .::··..::····::..::··. | .:·..::··..::··  .:::··..::·:
  :·::.··:::. ··::..··::. ··::.. | ..::··. .:·::·:. .::··.. | ..::·· .::··..::·· .:::··.::·:
  :·:.··:::. ··::..··::..··::..--<b>-@-</b>--..::··..::::..::··..--<b>-@-</b>--..::··..::··..::·· .:::··.:·:
  :·::.··:::. ··::..··::. ··::.. | ..::··. .:·::·:. .::··.. | ..::·· .::··..::·· .:::··.::·:
  :·::..··:::.  ··::..··::..··:. | .::··..::····::..::··. | .:·..::··..::··  .:::··..::·:
  ::·::. .··:::.  ··::..··::. .  | . .::··:..::··:..::··. | . .::··..::··  .:::··. .::·::
  .::·::. .··:::.  ··::. .··::.. | ..::··. .::··. .::··.. | ..::··. .::··  .:::··. .::·::.
   .::·::. .··:::.  ··::.. ··::. | .::··  ::··::  ··::. | .::·· ..::··  .:::··. .::·::.
    .::··::. .··::::. .··::.. ·:. | .:·::··:.  .::··::·. | .:· ..::··. .::::··. .::··::.
      .::··::. ..··::::..  ··::. /|\ .::··::····::··::. /|\ .::··  ..::::··.. .::··::.
        .::··:::.  ..··::::..   /||\  ..::··  ··::..  /||\   ..::::··..  .:::··::.
           .::··:::.   ..··::::/||\ ::··    ··::··    ··::/||\::::··..   .:::··::.
              .::··::::.    ··::||::··  ··::    ::··  ··::||::··    .::::··::.
                  .::··::::::::::::··::.            .::··::::::::::::··::.
                      .·::··::··::·.                    .·::··::··::·.

                                   Q    U    A    S    A    R
</pre>
</div>

# Quasar

Quasar is a Claude Code plugin for long, multi-step coding work. You plan the work
as a **nebula**: a spec split into phases, each with success criteria that can be
checked and a proof that shows it working. Then **quasar loops** carry it out:
for each phase a coder works until the criteria pass, a fresh reviewer judges
the result, and the loop repeats until the reviewer agrees. Phases run in
dependency order, in parallel where they can, and the finished work lands in
pull requests with its proof: a stack of one per phase, a single one, or none,
as the planner chose for the nebula.

There are four roles:

- **Planner:** holds the context, writes the nebula, and is the only role that
  may change the spec. Its memory lives in the nebula files, so any later session
  can pick it up again.
- **Spec reviewer:** reads each phase cold, before any code is written, and
  reports what a coder couldn't work out from the files alone, and where the
  spec and the Request don't match.
- **Coder:** implements one phase. It keeps its context for the whole phase,
  through every review round. It reads the Request as intent; the phase's
  criteria still decide.
- **Reviewer:** judges a phase against its criteria. A new one is used for every
  review, seeing only the spec and the diff, so it never anchors on earlier
  rounds. It never judges a phase by the Request; the final review of the whole
  nebula checks the work does what was asked.

Everyone except the planner starts with no memory of the planning conversation.
If the spec isn't enough for them, the spec is what gets fixed. What was asked
reaches them unchanged: `nebula.md` can start with a `## Request` section that
quotes the words that asked for the work, from you or whoever else asked, each
with its date and source, and Decisions says how the planner read any ambiguous
part. The Request stays out of pull requests, proofs and the fast judge.

## Install

```bash
claude plugin marketplace add papapumpkin/quasar
claude plugin install quasar@quasar
```

Requires macOS or Linux, `git` and `python3` (standard library only). The GitHub CLI (`gh`) is
used to open the pull request when it's available.

## Use

```
/quasar:nebula make the loop package testable without a real terminal
/quasar:show loop-testability
/quasar:run loop-testability
/quasar:dream
/quasar:audit scripts
```

`/quasar:nebula` studies the code, writes the nebula, has spec reviewers read
each phase cold, and fixes what they couldn't work out. `/quasar:run` executes it
without stopping for approval and opens the pull request. Run it again to resume
an interrupted nebula. `/quasar:dream` learns from past nebulas on demand (see
[Dreaming](#dreaming)); ask it to show the lessons and it only prints them.
`/quasar:audit` looks for bugs in any repository's code and reproduces them (see
[Auditing](#auditing)).

`/quasar:show` opens the whole nebula in your browser as one page, written for
you first. It opens on an overview: what the nebula is for, what was asked (its
Request, when it has one), a status chip for each phase with what it depends on,
and a "Needs you" list that shows only what needs you (approving, `validate`
errors, open comments, spec defects, with the coder's full report when one was
kept). Each phase is a
card with its goal, its Done when items, its latest review with pass and fail
marks (or the fast judge's approval, when its gate approved the phase), the
fast judge's latest verdict and whether it agrees with the reviewer, and its
proof results. Everything written for the agents (background,
context, contracts, hints, commands) stays on the page, collapsed under "Agent
details".

Select any text to comment on it, the way you would in a shared document; reply
to a thread or resolve it on the page. Ask your agent to address the comments and
it fixes the spec and answers each thread; the page updates by itself. When you
are happy with the spec, press **Approve nebula**. Approval covers the whole
nebula, and the page tells you if the spec changes after you approved it. Only
you approve: agents never do, and no command does. `/quasar:run` never waits for
approval.

The page follows your system's dark mode. Click highlighted text to jump to its
comment, or a comment's quote to jump to the text. Sections that changed since
you last looked carry a "changed" badge until you press **Mark all seen**, so
you can catch up between visits, even after the page's server has restarted.

The page is served from your own machine by `quasar.py`, so it needs no account
and works with any agent, or none:

```bash
quasar.py view <name>                       # open the page (stops itself when idle)
quasar.py comments <name>                   # print the open comments
quasar.py comments <name> --reply c2 "Split into two criteria." --resolve c2
quasar.py render <name>                     # the whole nebula as plain Markdown, for agents
quasar.py findings [<name> ...] [--json]    # what reviewers rejected, and the first-review pass rate
quasar.py signals [<name> ...] [--json]     # what past nebulas teach: comments, findings, failed checks, outcomes
quasar.py lessons [--all]                   # the repository's lessons, for the planner (--all: watch list too)
quasar.py lessons --check [FILE]            # check the lessons file; --path prints where it lives
quasar.py judge-setup [--dry-run]           # install, start and configure the fast judge's local model
quasar.py judge-stop                        # unload it, and stop its server if judge-setup started it
quasar.py judge-probe                       # check the fast judge's decision model answers correctly
quasar.py judge-gate                        # print gate: on or gate: off, from the config alone
quasar.py judge <name> <phase> <sha> [--notes FILE]   # record the fast judge's shadow verdict
quasar.py judge-report <name> [--all] [--json]        # compare the fast judge with the reviewer
quasar.py agent <name> <phase|-> <role> <agent-id>    # record an agent and its transcript in the ledger
```

`quasar.py signals` gathers what the repository's nebulas can teach, from their
files and git: your comments and the Decisions, review findings with their
`Catch:` tags, failed checks, rebases and spec defects, phases that went clean,
the first-review pass rate, and what became of each landed phase on the base
branch (merged, reverted, or patched by later commits). It only reads.

The fast judge is described in [Fast judge (shadow mode)](#fast-judge-shadow-mode).

An audit's records are kept by `quasar.py audit`, which the [audit skill](#auditing) runs:

```bash
quasar.py audit start [--range A..B] [PATH ...]   # new audit of HEAD (or B); prints {"id", "dir", "sha", "range", "paths"}
quasar.py audit checkout <id> <name>              # a detached worktree of the audited commit, for a verifier
quasar.py audit record <id> findings FILE         # one reviewer's findings; prints their ids (<reviewer>-1, ...)
quasar.py audit record <id> issues FILE           # findings merged into issues I1, I2, ...; each finding in exactly one
quasar.py audit record <id> verifications FILE    # verifiers' results; a later result for an issue replaces the earlier
quasar.py audit report <id>                       # write report.md; print its path and the counts
quasar.py audit clean <id>                        # remove the audit's checkouts; keep its records and report
```

`record` refuses a file that doesn't match its shape exactly, names the first
problem and stores nothing. Findings can change until issues are recorded, and
issues until verifications are. Before storing, it replaces local paths in every
string: the audit's checkouts become `<checkout>`, the rest of the audit folder
`<audit>`, the repository `<repo>` and your home directory `~`. Reviewer ids and
checkout names are lowercase letters, digits and `-`. The report lists confirmed
issues with their reproductions first, then unconfirmed, refuted, not yet verified
and nit issues one line each, then each reviewer's lens, its confirmed issues and
how many of those only it found.

## How a run works

1. The scheduler lists the phases whose dependencies have passed and starts each
   one in its own git worktree, on a branch off `quasar/<nebula>`.
2. **The quasar loop** for each phase:
   - the coder implements, commits and runs the phase's checks until they pass;
   - the checks and then the phase's **proof** commands run in a clean checkout of
     that exact commit. The proof output is captured as evidence that the phase
     works (not just that nothing broke). A proof command that prints more than
     200 lines fails the check, so its result is never cut off: filter the output
     in the command;
   - a new reviewer judges each "Done when" item and the proof against the code.
     Next to it, the [fast judge](#fast-judge-shadow-mode) records its own verdict
     on the same commit in shadow mode: nothing acts on it unless you turn on its
     [gate](#the-gate-escalate-when-unsure), which is off by default;
   - the scheduler records every verdict with `quasar.py review`. A failing review
     goes back to the same coder, which keeps its context. After 5 failed reviews
     the scheduler checks whether the spec is at fault, fixes it or marks the phase
     a spec defect;
   - once a review passes, `quasar.py land` fast-forwards `quasar/<nebula>` to the
     approved commit. Any other commit is refused. If another phase got there
     first, the coder rebases and checks again. The approval carries over only if the
     phase's changed lines are identical (unchanged lines around them, such as
     another phase's edit nearby, don't count); otherwise, a new reviewer checks them.
   - the script counts checks, failed reviews, rebases and spec defects per phase;
     `quasar.py status` shows them.
   - every review round is kept. `quasar.py findings` lists what reviewers
     rejected (failed criteria, a failed proof, blocking issues) in one nebula, or
     in every nebula of the repository when you name none, and how many phases
     passed their first review. That pass rate shows how well the loop works, and
     corrections that keep coming back are the ones worth turning into checks.
     `--json` gives the same rounds, pass rounds included, for agents.
   - every run command (`start`, `check`, `review`, `land`, `set`) appends one
     event to the nebula's **ledger**, `ledger.jsonl`: which commands a check
     failed and how long it took (its `seconds` field, rounded to 0.1 s), each
     review's round, how each land ended, and which version of quasar's
     prompts was in use. The scheduler runs
     `quasar.py agent` after spawning each coder, reviewer and spec reviewer, so
     the ledger also says which agent did the work and where its transcript is.
     A ledger write that fails prints a warning and changes nothing else.
3. A coder that finds a criterion contradictory or impossible reports a
   **spec defect** instead of working around it. The scheduler keeps the coder's
   full report with `quasar.py set <name> <phase> spec-defect --note "<summary>"
   --report FILE`, as `defects/<phase>/001.md`, `002.md`, ...; the note stays the
   one-line summary in `status`. The planner reads the latest report, fixes the
   spec, records why, and the phase continues. Coders can't change their own criteria:
   the scheduler refuses to run checks after the phase file, or anything in
   `nebula.md` except its decision log, changes underneath it.
4. When every phase has passed, one more reviewer checks the whole change
   against the nebula's goal. Problems become new fix-up phases.
5. Not every phase's code belongs in version control. A phase marked
   `lands: false` (a one-off migration script, a smoke test against a live
   system, a dry run) goes through the same loop and review, but its commits stay
   on a local branch and never merge. Its proof is shown in the pull request of
   the phase it tested.
6. The work reaches pull requests in the shape `pr:` in `nebula.md` names,
   which the planner picks by a rule and records in Decisions, and which you can
   change by asking or with a page comment. By
   default (`stacked`) it is opened as **stacked pull requests**: one per phase,
   each built on the one before, in the order the phases landed. Each PR shows
   its phase's goal, criteria and proof. `pr: single` opens one PR for the whole
   nebula instead. `pr: none` pushes nothing and opens no PR: the work stays on
   the nebula branch, `quasar/<nebula>`, which a later nebula can use as its
   `base:` or you can merge yourself. Changing `pr:` mid-run restarts no phase.
7. Once the pull requests are open (or, for `pr: none`, once the run is done),
   the scheduler **dreams and hardens**. It runs
   the [dreamer](#dreaming) once, which updates the repository's lessons. When
   the dreamer finds corrections that a check or a guidance change could stop,
   the scheduler plans a **hardening nebula**, `<nebula>-hardening`: each of its
   phases makes one such change, removes old examples of the mistake, and proves
   the new check fails on the original mistake. It is validated and
   spec-reviewed, then offered as `/quasar:run <nebula>-hardening`, never run:
   merge and pull the first nebula's PRs before running it. After a `pr: none`
   run the hardening nebula is based on the nebula branch and is `pr: none`
   too, so it runs as is. The final message
   gives the first-review pass rate for the nebula and for the repository, the
   measure of how well the loop works. Dreaming never delays or changes the PRs,
   and a dreamer that fails only adds one line to that message.

The run starts `quasar.py judge-setup` in the background at the start and runs
`quasar.py judge-stop` at the end. Neither ever waits for, or depends on, the other.

## Dreaming

Quasar learns from its own runs. Memory comes from three kinds of evidence: what
you corrected by hand (your comments, spec changes after approval, spec
defects), outcomes (whether merged work was later reverted or patched), and
silence (phases that passed first time show what to keep doing). The
**dreamer** agent ([`agents/dreamer.md`](agents/dreamer.md)) reads it all with
`quasar.py signals`, keeps the repository's [lessons file](#where-things-live)
short and checked, and sends each correction that recurs to the cheapest place
that will stop it:

- a **check** or API change in the repository, when a test, lint rule or type
  check can catch the mistake;
- a **guidance** change to the agents' instructions, when only judgment can;
- a planner **lesson**, when the planner should write nebulas here differently.

The evidence rule keeps memory small: a lesson needs evidence from two different
nebulas, and an observation from one waits on the watch list. Checks and guidance
changes are proposed only for corrections that came back, with a reviewer's
`Catch:` saying how they could be caught. The planner reads the lessons before
planning, records each one it applied in Decisions (`Applied lesson L2: ...`), and
gives the file to the spec reviewers, so later dreams can see whether a lesson
helped.

`/quasar:dream` runs the dreamer on demand. Outcomes reflect your local base
branch, so pull before dreaming to see merges and reverts.

Nothing here needs Claude. Signals and lessons are plain script output and a
plain file: another coding agent can run `quasar.py signals` and
`quasar.py lessons`, follow `agents/dreamer.md` given the repository path and the
path to `quasar.py`, and check its rewrite with `quasar.py lessons --check`.

## Auditing

`/quasar:audit [PATH ... | A..B]` looks for real defects in a repository's code
and keeps only what it can reproduce. Three reviewers
([`agents/auditor.md`](agents/auditor.md)) read the same committed code
independently: a generalist, an edge-cases lens and a safety lens. Your session
merges their findings into distinct issues, and verifiers
([`agents/verifier.md`](agents/verifier.md)) try to show every bug and risk with
a command on a throwaway checkout of the audited commit. Nits are listed
without being verified.

Give it paths to narrow the audit (`/quasar:audit src/parser`), a range to audit
the changes in it (`/quasar:audit main..feature`), or nothing for the whole
repository. Only committed code is audited: `HEAD`, or the end of the range.
Nothing in your checkout or branches changes, and nothing is committed, pushed
or opened.

The report, `report.md` in the audit's folder (see
[Where things live](#where-things-live)), lists the confirmed issues with the
files, command and output that reproduce each, then the unconfirmed, refuted
and unverified ones and the nits, then how each reviewer did: the confirmed
issues it found and how many only it found. That tally is how later audits
re-check the default mix of reviewers. The skill ends by offering to plan a fix
nebula from the report with `/quasar:nebula`.

An audit is not dreaming. Dreaming learns from quasar's own run records
(reviews, findings, the ledger) and needs nebula history; an audit reads code,
reproduces bugs and needs only a git repository. When the repository has
nebulas, the reviewers may read them as evidence of what the code is meant to
do.

## Fast judge (shadow mode)

Next to every phase review, quasar asks a second, fast judge the same question:
should this commit pass? It judges from the **receipts** only: the phase's diff,
the proof that `quasar.py check` captured, and facts the script works out itself
(files added, changed and deleted, whether tests changed, whether the checked
commit is the one judged). The coder's report goes in last, labelled as a claim to
check against them. An LLM judge that reads a confident report first tends to
believe it over the evidence; asking small questions about the evidence catches
that. The fast judge's answers are recorded so you can see how often the two judges
agree, and later decide, with data, whether the fast judge should ever count.

**With the gate off, it never changes a run.** The gate is off by default (see
[The gate](#the-gate-escalate-when-unsure)). Then the judge is in shadow mode: its verdict doesn't change any
exit code, phase status, or anything the scheduler, coder or reviewer sees, and
its output never goes into an agent's prompt. If it isn't configured, its server
is down or it answers badly, `quasar.py judge` says so in one line and exits 0, and
the run goes on exactly as without it.

**It uses a System One decision model**: a model that only returns probabilities
over fixed answers (yes or no, or one of a few named options) and never writes
text. By default quasar asks every question in one `POST <url>/v1/systemone` call
(Jev's wire API; see **Variants** below for other ways) and turns the
probabilities into `pass`, `fail` or `unsure` itself. The
default is Nimble, a 9B decision model, served by a local Ollama, so nothing
leaves your machine and nothing costs money.

**Setup is automatic.** `/quasar:run` starts `quasar.py judge-setup` in the
background when a run starts, never waits for it, and runs `quasar.py judge-stop`
when the run ends or stops early. Reviews that happen before setup finishes (the
first Nimble download is about 9 GB) are recorded as "judge unavailable".

- `quasar.py judge-setup` goes through six steps and prints
  `setup: <step>: <ok|done|skipped|failed>: <detail>` for each, stopping at the
  first failure: **config** (writes `$QUASAR_HOME/judge.json` with the default URL
  and model if there is none), **binary** (installs Ollama with Homebrew, or on
  Linux with Ollama's official installer when root needs no password), **version**
  (upgrades an Ollama older than 0.35.0), **server** (starts Ollama with
  `brew services start ollama` or `ollama serve` if none is running), **model**
  (`ollama pull nimble`) and **probe** (the `judge-probe` check below). It exits 0
  when the probe passes. Running it again changes nothing that is already right.
  `--dry-run` prints what each step would do and changes nothing. The Ollama steps
  run only when the config names a local URL (`127.0.0.1` or `localhost`) and the
  model `nimble`; for any other server, setup only checks the config and runs the
  probe.
- `quasar.py judge-stop` unloads Nimble (`ollama stop nimble`, which frees about
  10 GB of memory) and stops the server only if `judge-setup` started it. A server
  you started yourself stays up, with your other models. If setup finds a server
  older than 0.35.0 (or than the installed Ollama) that it didn't start,
  including a Homebrew service you started, it fails and asks you to restart it
  yourself rather than stop it; it does the same when your Homebrew service
  doesn't answer. `judge-stop` always exits 0.

To set it up by hand: install Ollama 0.35.0 or later (older servers answer
`/v1/systemone` with 404), run `ollama pull nimble`, and write
`~/.quasar/judge.json` (`$QUASAR_HOME/judge.json`):

```json
{"url": "http://127.0.0.1:11434", "model": "nimble"}
```

Nimble's prompt must fit in **8,192 tokens**, receipts and questions together.
That is why `max_chars` defaults to 18000 characters: diffs run about three to four
characters per token, which leaves room for the questions and the server's own
template. The state says once, at the top, to judge only from the receipts, and
numbers the Done when items so `done_N` can ask about item N without quoting it.
Receipts over the budget are trimmed by structure (each diff file keeps its header
and first lines, each proof command its first and last lines), not cut from the
end; when even the headers don't fit, the last files or commands are left out and
the state says how many, so the request never passes `max_chars`.
`judge-probe` and every record show the server's `input_tokens`, so you can see
how close a phase came to the limit.

**Another server.** Quasar speaks only the Jev wire API, so any Jev-compatible
server works: set `url` and `model` (and `api_key` if it needs one). A judge on this machine
(`localhost`, `127.0.0.0/8` or `::1`) is always asked directly; any other URL goes
through your proxy settings (`HTTP_PROXY`, `HTTPS_PROXY` or the system's). Examples are
`razorback16/openjev` (local, on MLX or
vLLM) and Jev itself (hosted, needs `api_key`). `judge-setup` and `judge-stop`
leave such servers alone.

**Configuration.** The judge is off until `$QUASAR_HOME/judge.json` exists or
`QUASAR_JUDGE_URL` is set; then every key you don't set takes its default. An
environment variable overrides the file's key.

| `judge.json` key | Environment variable | Default | What it is |
| --- | --- | --- | --- |
| `url` | `QUASAR_JUDGE_URL` | `http://127.0.0.1:11434` | Server base URL; quasar posts to `<url>/v1/systemone` |
| `model` | `QUASAR_JUDGE_MODEL` | `nimble` | Model name sent with each request |
| `api_key` | `QUASAR_JUDGE_API_KEY` | none | Sent as `Authorization: Bearer <key>`, only when set |
| `timeout` | `QUASAR_JUDGE_TIMEOUT` | `60` | Seconds to wait for each request |
| `accept` | `QUASAR_JUDGE_ACCEPT` | `0.30` | p(accept) at or above this is `pass` |
| `reject` | `QUASAR_JUDGE_REJECT` | `0.05` | p(accept), or any question's p(yes), at or below this is `fail` |
| `max_chars` | `QUASAR_JUDGE_MAX_CHARS` | `18000` | Characters of receipts and questions sent in each request |
| `questions_per_call` | `QUASAR_JUDGE_QUESTIONS_PER_CALL` | `0` | Most questions in one request; 0 asks them all in one. Above 0, the verdict is asked in a request of its own |
| `state_mode` | `QUASAR_JUDGE_STATE_MODE` | `shared` | `shared`: every request carries the whole state. `per_question`: each request carries only the receipts its questions need |
| `temperature` | `QUASAR_JUDGE_TEMPERATURE` | `1` | T applied to every returned probability before any decision; 1 changes nothing |
| `gate` | `QUASAR_JUDGE_GATE` | `false` | Let a confident judge pass approve a phase without the reviewer (`true`/`false`; the variable takes `1`/`0` too). See **The gate** |
| `gate_accept` | `QUASAR_JUDGE_GATE_ACCEPT` | `0.9` | p(accept) at or above this, with no veto, is a gate pass. In (0, 1] |
| `gate_sample` | `QUASAR_JUDGE_GATE_SAMPLE` | `0.2` | Share of gate passes still sent to the reviewer, to keep measuring agreement. In [0, 1] |

`judge-setup` also reads `QUASAR_JUDGE_SETUP_WAIT` (default `30`: seconds to wait
for a server it started to answer) and `QUASAR_JUDGE_PLATFORM` (default: the
detected platform, `darwin` or `linux`; the tests use it to fake a machine).

**Variants.** The last three keys change how the judge asks, not what. With
`state_mode` `per_question`, the questions are grouped by the receipts they are
judged from, one request per group: the proof (`proof_shows_goal`,
`proof_clean`, `tests_run_in_proof`), the diff (`tests_added`, `in_scope`,
`no_scratch`, `docs_match`), the proof and the diff (`done_evidence`, every
`done_N` and the verdict), and `claims_backed`, the only one whose state carries
the coder's report. Every state keeps the spec and the facts, and drops the
sections it doesn't carry, so each receipt gets more of `max_chars`.
`questions_per_call` then splits each request (or the one shared request) into
requests of at most that many questions. `temperature` T is applied by quasar, not
the server: a yes/no p becomes sigmoid(logit(p) / T) and the verdict's
probabilities softmax(log p / T), so T above 1 softens the answers and below 1
sharpens them. Every record says which variant made it (`variant`) and how many
requests it took (`requests`); its `latency_ms` and `input_tokens` are totals over
those requests.

**The questions.** Every question is phrased so "yes" means good. Asked about
every phase:

- `claims_backed`: is every claim in the coder's report backed by the diff or the proof?
- `proof_shows_goal`: does the proof show the Goal's behaviour running, not only a generic test run?
- `proof_clean`: is the proof output free of errors, failures, tracebacks and skipped tests?
- `tests_added`: does the diff add or change tests for the behaviour it changes? (not asked for `lands: false`)
- `in_scope`: does the diff stay within the Goal and out of the Out of scope list?
- `no_scratch`: is the diff free of scratch, debug or one-off files the spec doesn't ask for? (not asked for `lands: false`)
- `done_evidence`: does every Done when item have visible evidence in the diff or the proof?
- `done_1`, `done_2`, ...: does the diff or proof show Done when item N met? One per item, up to 12.
- `tests_run_in_proof`: does the proof show the added or changed tests running? Only when the diff changes tests.
- `docs_match`: do the diff's Markdown changes describe what its other changes do? Only when it changes Markdown and other files.
- `verdict`: accept, redo (the coder should fix it) or stop (the spec looks wrong).

**Checking it.** `quasar.py judge-probe` asks the configured model one question
about a step whose report claims an email was scheduled while the receipts show
the call failed. It prints the URL, model, P(yes), `input_tokens` and latency, and
exits 0 when the model answers "no" (or the judge isn't configured) and 1 when it
believes the claim, the server is unavailable or the config is invalid.

**Reading the record.** `quasar.py judge` appends a `"kind": "judge"` line to
`judgements/<phase>.jsonl` and `quasar.py review` a `"kind": "review"` line, so the
two can be paired by commit. Each phase card on the `/quasar:show` page shows the
latest judge line under the review, as
`` pass · p(accept)=0.91 · `nimble` · agrees with the reviewer (pass) ``, with the
questions answered below 0.5 inside. `quasar.py judge-report <name>` pairs each
review with the judge's last decision on the same commit before it and prints:
how many reviews were judged; a pass/fail/unsure table against the reviewer's
verdict for both rules below, with how often they agree; vetoes by question;
calibration, the share of reviews the reviewer passed in each p(accept) band
(a judge worth trusting passes more often in higher bands); mean p(yes) per
question for passed and failed reviews; latency and the largest `input_tokens`;
and every disagreement, with its low answers and the reviewer's report. `--all`
covers every nebula of the repository; `--json` prints the same data as JSON. A
judgements line it can't read (cut off mid-write, say) is skipped, and stderr says
how many were.

**The decision.** With p(accept) from the `verdict` question:
p(accept) >= `accept` (0.30) is `pass`, p(accept) <= `reject` (0.05) is `fail`,
and anything between is `unsure`: the model isn't confident either way, so the
report leaves that review out of the agreement figures and the page makes no
comparison. A confident "no" (p(yes) <= `reject`) on any yes/no question
also makes the decision `fail`, whatever the verdict says. The record keeps both
`decision` (with these vetoes) and `verdict_decision` (the verdict alone), and the
report compares each with the reviewer, so shadow data shows which rule and which
thresholds track the reviewer best before the judge is ever allowed to decide.

### The gate (escalate when unsure)

The gate lets a confident fast judge approve a phase without the Claude
reviewer, which saves the reviewer's tokens and the minutes a review takes. It
is **off by default** and nothing turns it on but you: set `"gate": true` in
`judge.json` (or `QUASAR_JUDGE_GATE=1`). `quasar.py judge-gate` prints
`gate: on` or `gate: off` from the config alone, without calling the model; a
missing or invalid config is `gate: off`.

Every judge record carries `gate`, and `quasar.py judge` prints it as its last
line, `gate: <value>`:

- **`off`**: the gate is off. Everything is as in shadow mode.
- **`pass`**: no veto (no yes/no answer at or below `reject`) and p(accept) at or
  above `gate_accept`. p(accept) is the recorded one, after any `temperature`.
- **`sampled`**: it would pass, but this sha is in the `gate_sample` share that is
  still reviewed. The draw is fixed by the sha: sampled when
  `int(sha[:8], 16) / 16**8 < gate_sample`.
- **`review`**: anything else, including a judge call that failed.

With the gate on, `/quasar:run` judges each READY commit first. On `gate: pass`
it records `quasar.py review <name> <phase> <sha> pass --by-judge` and lands the
phase; on anything else (`sampled`, `review`, no `gate:` line, a judge that is
unreachable or cut off) it spawns the reviewer as usual. `review --by-judge`
refuses unless the gate is on, checks and proof are current at the sha, and the
sha's latest judgement says `gate: pass`; it takes no `fail` and no `--report`.
It approves the sha as a reviewer's pass does, writes `reviews/<phase>.md`
saying the fast judge approved it (model, p(accept), threshold), keeps no review
round, and records `"by": "judge"` on its `judgements/` line and ledger event.
The whole-nebula final review always uses the Claude reviewer, gate on or off.

**Reading its effect.** Gate approvals are not reviewer verdicts: `judge-report`
doesn't pair them, `findings` and `signals` don't count them as review rounds,
and the page marks the phase "Approved by the fast judge". `judge-report` adds a
section once the gate has done anything: how many phases it approved without the
reviewer, and how many sampled gate passes the reviewer passed. A sampled pass
the reviewer fails is one the gate would have let through. Before turning the
gate on, read the [experiment](#experiments) report for the threshold it
supports. Its cases have no coder report, which the live judge gets, so
`claims_backed` there sees less than it will with the gate on.

### What the experiment found

On 2026-12-03 the [experiment](#experiments) `judge-tuning` tested whether giving
Nimble fewer questions per request, or only each question's evidence, raises
coverage at zero misses over today's judge. It ran 130 cases from this
repository's history: 25 real past reviews (all `pass`), 95 scripted failing
cases (25 `failing_proof`, 22 `no_tests`, 24 `scratch_file`, 24 `wrong_spec`) and
10 hand-written failing cases with subtle defects. Split by nebula, the fit half
had 13 passing and 56 failing cases, the test half 12 and 49. No arm had an error.

| arm | role | t | covered / passing test | test misses | median latency | cost |
| --- | --- | --- | --- | --- | --- | --- |
| `judge-default` (today's judge) | baseline | 0.843 | 0/12 (0%) | 1 | 19.7 s | $0 |
| `judge-qpc2` (`questions_per_call` 2) | candidate | 0.991 | 3/12 (25%) | 5 | 61.8 s | $0 |
| `judge-per-question` (`state_mode` `per_question`) | candidate | 0.937 | 0/12 (0%) | 0 | 40.2 s | $0 |
| `claude-haiku` (same state and questions) | reference | 0.850 | 0/12 (0%) | 0 | 8.4 s | $0.32 |

**No winner; the hypothesis is not supported.** `judge-qpc2` answers near
p(accept) 1.0 for good and bad phases alike; `judge-per-question` had no misses
but covered no more passing cases than the baseline (it needed two more). A few
planted failures scored above every real passing case on each arm. Claude Haiku,
a reference that can't win, also covered none, but was the best calibrated
(expected calibration error 0.105, the judge arms 0.242 to 0.622) and the fastest.

**What changed in the defaults: nothing.** With no winner, `questions_per_call`
stays 0 and `state_mode` `shared`. `gate_accept` stays 0.9 because the default
judge had a test miss, so the data supports no threshold for it. `temperature`
stays 1.0 (a fitted one changes no coverage, only the shadow bands) and `gate`
stays off.

**Turning the gate on is not supported by this data.** At `gate_accept` 0.9 the
default judge would have approved 0 of 12 passing test cases, saving no reviews,
and one failing case (a phase with its tests removed, p(accept) 0.905). Known
limit: the cases had no coder report, which the live judge gets, so
`claims_backed` saw less than it will in a run; watch `judge-report` on shadow
records. The gate is off. If a later experiment supports a threshold, set
`"gate": true` and that `"gate_accept"` in `judge.json` (or `QUASAR_JUDGE_GATE=1`
and `QUASAR_JUDGE_GATE_ACCEPT`), and keep `gate_sample` above 0.

**Rerunning it.** From the repository's root, run `quasar.py experiment cases
--rebuild` (written cases are kept), then `quasar.py experiment run FILE` (the
judge arms need Nimble, see `judge-setup`) and `quasar.py experiment report
RUN-ID`. FILE needs a new `name`, `"case_kind": "review"`, `"scorer": "gate"`,
`"baseline": "judge-default"`, `"budget_usd": 10` and the arms
`{"name": "judge-default", "kind": "judge", "options": {}}`, `judge-qpc2` with
`{"questions_per_call": 2}`, `judge-per-question` with
`{"state_mode": "per_question"}` and `{"name": "claude-haiku", "kind": "claude",
"options": {"model": "haiku"}}`. `quasar.py experiment report judge-tuning`
reprints the original report.

## Experiments

`quasar.py experiment` is an A/B tool: it runs a set of variants ("arms") over
labelled cases and writes a report that scores them and says whether the
experiment's hypothesis is supported. Run it from the root of any repository:

```bash
quasar.py experiment cases [--rebuild] [--exclude NEBULA]   # build cases from past reviews; print counts as JSON
quasar.py experiment cases --summary                        # the same counts, without building
quasar.py experiment add-case FILE                          # check, scrub and store a written case
quasar.py experiment run FILE [--limit N]                   # run every arm on every case; prints the run id
quasar.py experiment report (RUN-ID | --latest)             # (re)write and print the run's report.md
```

**Cases.** A case is a JSON object with exactly `id` (lowercase letters, digits
and `-`), `kind` (a registered case kind), `group` (the unit the split assigns to
a half), `source` (`real`, `scripted` or `written`), `label` (a string; the scorer
says which labels it reads), `defect` (a string or null) and `data` (an object
whose shape the case kind checks). `add-case` takes only `written` cases and
refuses an id that is already stored.

The built-in `review` kind is a past phase review: `group` is the nebula, `label`
`pass` or `fail`, and `data` has exactly `nebula`, `phase`, `sha`, `phase_file`
(`{"lands": bool, "body": str}`), `spec` (the phase's sections), `facts` (as the
fast judge computes them; `experiment.review_facts(data)` gives them for a written
case), `proof`, `diff` and `notes` (null: coders' reports weren't kept).
`experiment cases` builds one real case per past phase whose saved proof's commit
was reviewed, labelled by the latest review at that commit, with the phase's own
diff against the nebula as it was just before the phase landed. It skips, and
counts, phases with no review rounds (`no_reviews`), that never landed
(`not_landed`), with no review at the proof's commit (`proof_mismatch`) or whose
commit is gone (`missing_commit`). From each real passing case it then scripts
failing ones: `no_tests` (the test changes removed), `failing_proof` (the last
proof command fails with a traceback), `wrong_spec` (another nebula's phase spec,
from the same half) and `scratch_file` (a debug script added). Real and scripted
cases together are capped at 120, real first; written cases come on top. Building
keeps the stored cases unless `--rebuild`, and never removes written ones.

**Experiments.** FILE is `{"name", "hypothesis", "case_kind", "scorer",
"baseline", "candidates", "arms": [{"name", "kind", "options"}], "budget_usd"}`;
`candidates` is optional (default: every arm but the baseline), and arms that are
neither baseline nor candidate are references: scored and reported, never the
winner. `name` is the run id. `run` goes through the stored cases of `case_kind`
in id order (the first N with `--limit`) and appends one line per case and arm to
`results.jsonl`: `{"case", "arm", "output", "latency_ms", "input_tokens",
"cost_usd", "error"}`. Running the same FILE again resumes: pairs with a result
are skipped and pairs with an error run again. A different FILE with the same name
is refused. An arm stops once its summed `cost_usd` passes `budget_usd`; the cases
it didn't run count as errors, and the report says so.

**Scorers.** `gate` reads `output.p_accept` and `output.answers` (yes/no question
ids to probabilities) on `pass`/`fail` cases. Groups are sorted by the sha256 of
their name and alternately put in the fit and test halves. An arm's threshold t is
the highest p(accept) among its failing fit cases; a test case is covered when
p(accept) > t and no answer is <= 0.05. The headline is coverage at zero misses:
covered passing test cases over scored passing test cases, where any covered
failing test case is a miss. Among the baseline and candidates with a threshold,
no misses and errors on at most 10% of the cases, the highest coverage wins, a
lower median latency breaking a tie; a candidate must cover at least two more
passing test cases than the baseline (zero when the baseline doesn't qualify),
otherwise the baseline wins, or no arm. The report also shows the expected
calibration error on the test half and a temperature fitted on the fit half, for
information. `accuracy` reads `output.label` and scores the share of test cases
predicted right, with the same error limit, margin and tie-break. The hypothesis
is supported when the winner is a candidate.

**Extending it.** Case kinds, arm kinds and scorers are registries in
`scripts/experiment.py`, so a new idea is a new entry:

- `register_case_kind(kind, check, build=None)`: `check(data)` raises
  `ValueError` on a bad `data`; `build(repo, exclude)`, if given, returns
  `(cases, skip counts)` for `experiment cases`.
- `register_arm(kind, fn)`: `fn(options, case)` returns `output`, `latency_ms`,
  `input_tokens`, `cost_usd` (null counts as 0) and `error`, and reports a failure
  in `error` instead of raising. The built-in `judge` arm runs the fast judge on a
  `review` case with your judge config, any of `model`, `questions_per_call`,
  `state_mode` and `temperature` replaced by its options; it costs nothing, and an
  unconfigured or unavailable judge is an `error`. The built-in `claude` arm asks a
  Claude model (option `model`, default `haiku`) the default judge's questions
  about the same shared state, through an isolated `claude -p` with no tools; its
  reply gives each yes/no question a probability and the verdict one per option,
  clamped to [0, 1] and the verdict normalised, and its `cost_usd` is what the call
  reports. The built-in `fake` arm, for tests, returns
  p(accept) `pass_p` or `fail_p` by the case's label, `answers` as given, an error
  on every `error_every`th case, or the case's label with `label_from_case`.
- `register_scorer(name, fn)`: `fn(cases, results, experiment)` gets the cases
  the run reached and, per arm, each case's latest result (None when not run),
  and returns `{"arms": {...}, "winner": arm or None, "lines": [...]}`;
  `pick_winner` applies the shared baseline, margin and tie-break rules.

## Where things live

Nebulas are kept out of your repository, under `~/.quasar/<repo>-<hash>/<nebula>/`
(set `QUASAR_HOME` to move it):

```
nebula.md        request, goal, background, constraints, checks, decision log, and `pr:`, the
                 PR shape: stacked (default), single, or none (no push, no PR; the work
                 stays on the nebula branch)
phases/*.md      one file per phase: goal, context, contracts, done when, out of scope
state.json       phase status, commits and handoff notes (written by the scheduler)
proofs/*.md      each phase's captured proof output
reviews/*.md     each phase's latest reviewer report, with its verdict, or the fast judge's
                 approval when the gate approved it; the review page hides
                 reviews/<id>.md once the phase's spec changes, until the next review
reviews/<phase>/ every review round of the phase, kept as 001.md, 002.md, ...
defects/<phase>/ every spec-defect report a coder made for the phase, kept as 001.md, 002.md, ...
judgements/*.jsonl  each phase's fast judge verdicts and reviewer verdicts (and gate approvals,
                 with "by": "judge"), one JSON line each
ledger.jsonl     the run's events, one JSON line each: starts, checks, reviews, lands, status
                 changes and agents with their transcript paths
comments.json    review comments from `quasar.py view`
seen.json        what the review page last showed you, for its "changed" marks
worktrees/       one worktree per running phase
checkouts/       temporary clean checkouts for checks and proof
scratch/         the run's own files (reports and notes it passes to quasar.py), private
                 to you (mode 0700)
```

Audits are kept beside the nebulas, under `~/.quasar/<repo>-<hash>/audits/<id>/`
(`<id>` is the start time, `YYYYMMDD-HHMMSS`), so `audits` can't be a nebula's
name and commands that list nebulas skip it:

```
scope.json         the audited commit, the range (or null) and the paths ([] for all)
findings/*.json    each reviewer's findings, with their ids
issues.json        the merged issues, numbered I1, I2, ...
verifications.json each verified issue's kind, outcome, files, command, output and explanation
report.md          the report, written by `quasar.py audit report`
checkouts/         verifiers' throwaway worktrees, removed by `quasar.py audit clean`
```

Experiments are kept beside them too, under
`~/.quasar/<repo>-<hash>/experiments/`, so `experiments` can't be a nebula's name
either. Everything stored there has the repository path replaced with `<repo>`,
the experiments folder with `<experiments>` and the home directory with `~`:

```
cases/<id>.json            one labelled case each (see Experiments)
skipped.json               the skip counts of the last `quasar.py experiment cases`
runs/<name>/experiment.json  a copy of the experiment file
runs/<name>/results.jsonl  one result per case and arm, appended as they run
runs/<name>/report.md      the report, written by `run` and `quasar.py experiment report`
```

The fast judge keeps its config and server state at the top of `QUASAR_HOME`:
`judge.json` (its configuration), and `judge-server.json`, `judge-stop.marker` and
`ollama.log`, which `judge-setup` and `judge-stop` use to stop only a server they
started.

The ledger stays local, like everything here: it never goes into a pull request,
a proof or the review page. The transcripts it points to stay where Claude Code
wrote them, under `$CLAUDE_CONFIG_DIR` (default `~/.claude`).

The format is documented in [`skills/nebula/FORMAT.md`](skills/nebula/FORMAT.md).

Each repository also has one **lessons file**, `lessons.md`, beside its nebula
folders. It is short on purpose. `## Lessons` holds what the planner should act
on; each lesson needs evidence from two different nebulas. `## Watching` holds
observations seen in one nebula so far, waiting for a second. Each entry is one
line, or a few indented continuation lines, and ends with the nebulas that showed
it:

```
## Lessons
- [L1] Put each new command's tests in their own file. (seen: nebula-a, nebula-b)

## Watching
- [W1] A proof that prints nothing was hard to review. (seen: nebula-c)
```

Ids are `L<number>` under Lessons and `W<number>` under Watching, unique in the
file. Each list holds at most 15 entries of at most 60 words, and every name in a
seen list must be a nebula of the repository. `quasar.py lessons --check` enforces
all of this and names the line, the entry and the fix for every error.
`quasar.py lessons` prints the Lessons entries with their ids for an agent to
read, and refuses an invalid file.

## Safety

A `PreToolUse` hook guards every shell command that runs in, or points into,
`QUASAR_HOME`. It blocks `git push` (also `git -C <dir> push`), `gh pr create`,
`gh pr merge`, `git update-ref`, `git branch` with `-d`, `-D`, `--delete`, `-m`,
`-M`, `--move`, `-f` or `--force`, `git worktree remove`, `prune` or `move`, and
`--no-verify` on any git command, also after a shell keyword or wrapper such as
`do`, `then`, `{`, `!`, `time -p`, `env -i`, `timeout 10`, `nice -n 10`,
`sudo -u root` or `xargs -n1`. Text in quotes and heredoc bodies is ignored, so a
commit message can mention these, except a heredoc run by a shell (`bash <<EOF`),
whose lines are checked as commands. Only the scheduler pushes, and only
`quasar/` branches, from your repository. Commands outside `QUASAR_HOME` are
untouched, so the plugin doesn't change git in your other sessions.

The script records a hash of each phase's proof and refuses to record a passing
review, land the phase or put it in a pull request if the file was edited. It
also refuses a report given to `review --report`, `set --report` or
`judge --notes` when the file itself is a symlink, so a link planted at that path
can't become the evidence for a verdict.

Setup, check and proof commands get no input and have a time limit: 600 seconds
each, or `timeout:` in `nebula.md`. The script can't tell whether a reviewer really
gave an approval; the scheduler's instructions cover that.

The review page's server answers only its own address, and it refuses with 403
any change (approving, commenting, sending comments, marking seen) that doesn't
carry the page's own `Origin` header. Browsers always send it; `curl` and other
scripts don't unless told to, so a careless agent command can't approve for you.
Approve also sends the fingerprint of the spec the page showed, and is refused
(409) if the spec has changed since, so an edit you never saw is never approved.
An agent that sets the header itself can still approve: like the rest of this
section, this catches mistakes, it doesn't stop a determined agent.

**These protections catch mistakes; they are not a sandbox.** Agents run with your
permissions. The hook doesn't look inside `bash -c "..."`, `eval` or `$(...)`,
at git options other than `-C` before the subcommand (`git -c k=v push`,
`git --git-dir=... push`), at bundled short flags (`git branch -Df x`), at a
heredoc piped into a shell (`cat <<EOF | bash`), or past wrapper options other
than those it knows (`sudo --user root git push`). Scripts and git aliases can
get around it too, and an agent that edits `state.json` can get around the
script's checks. Use a container or
restricted account for code you don't trust. Proof output goes into pull requests,
so it must not contain secrets.

## Evaluating skills

The `skill-eval` skill measures what a skill or agent prompt actually teaches a
model, and `scripts/skilleval.py` does the work. It splits the file into about
25 atoms (a question and the answer the file implies), asks Haiku each question
without and with the file in context, and has Sonnet judge every answer
leniently (the idea) and strictly (the exact details). Each atom is then
`redundant` (known anyway: may be cut), `harmful` (the file made things worse:
fix first), `novel` (the file teaches it: keep) or `ineffective` (the file fails
to teach it: rewrite). Ask your agent to evaluate a skill, or run the commands
yourself from the root of the repository that holds it:

```bash
skilleval.py atomize <file> --out evals/skills/<target>     # write atoms.json (--draw N or --count N for a fresh set)
skilleval.py probe <file> --atoms evals/skills/<target>/atoms.json --out evals/skills/<target>/results-baseline.json --samples 3
skilleval.py report evals/skills/<target>/results-baseline.json [--html OUT]   # outcomes per atom and per line
skilleval.py probe <file> --atoms evals/skills/<target>/atoms.json --out evals/skills/<target>/results.json --samples 3
skilleval.py compare evals/skills/<target>/results-baseline.json evals/skills/<target>/results.json --skill <file> --no-harmful [--waivers FILE]
```

Probing calls real models through `claude -p`, a few dollars per skill at most;
`--samples 3` roughly triples that. Each call runs in an empty temporary
directory with Claude Code's auto-memory off, so answers see only the prompt and
the skill, never your project memory or repository. Every call is cached on
disk, so re-running on unchanged files is free; a malformed reply is not cached,
so the next run asks again. `compare` exits 1 if the edited file stopped
teaching anything the original taught (strict, with the file in context), or,
with `--no-harmful`, if it has a harmful atom; a waivers file is a JSON object
of atom id to reason, for sampling flips and bad atoms only. Keep the atoms and
results in `evals/skills/<target>/` so later edits can be compared with the
baseline. `skilleval.py <command> --help` has every flag.

## Plugin contents

| Part | What it does |
| --- | --- |
| `skills/nebula` | Planner: plans a nebula, runs the spec review, fixes spec defects |
| `skills/run` | Scheduler: runs the quasar loops, final review and pull request |
| `skills/show` | Opens a nebula as a page to read and comment on, and applies the comments |
| `skills/dream` | Runs the dreamer on demand, or shows the lessons |
| `skills/audit` | Audits a repository's code: three reviewers, merged issues, reproduced bugs, a report |
| `skills/skill-eval` | Measures what a skill or agent prompt teaches a model, and edits it by the evidence |
| `agents/coder.md` | Coder for one phase |
| `agents/reviewer.md` | Fresh reviewer for a phase or the whole nebula |
| `agents/spec-reviewer.md` | Fresh reviewer for the spec, before any code |
| `agents/dreamer.md` | Learns from past nebulas: rewrites the lessons file and proposes hardening |
| `agents/auditor.md` | Audit reviewer: reads one scope of a repository through one lens and reports defects |
| `agents/verifier.md` | Audit verifier: tries to reproduce reported issues in a throwaway checkout |
| `scripts/quasar.py` | Deterministic bookkeeping: validation, dependency order, worktrees, checks, reviews, landing, the review page |
| `scripts/ledger.py` | The run ledger: appends each run event to `ledger.jsonl` and finds agent transcripts |
| `scripts/judge.py` | The fast judge: Jev API client, questions, decision rule and `judge-report` |
| `scripts/audit.py` | An audit's records, checkouts and report, behind `audit` |
| `scripts/experiment.py` | Experiments behind `experiment`: case kinds, arm kinds and scorers as registries, runs and reports |
| `scripts/lessons.py` | The lessons file: its path, format and checks behind `lessons` |
| `scripts/dream_signals.py` | Gathers what past nebulas teach from their files and git, behind `signals` |
| `scripts/judge_setup.py` | `judge-setup` and `judge-stop`: readies and releases a local Ollama serving Nimble |
| `scripts/skilleval.py` | Skill evaluation: `atomize`, `probe`, `report` and `compare`, calling models through `claude -p` with an on-disk cache |
| `scripts/view.py`, `view.html` | The local review page: Markdown rendering, comments, web server |
| `scripts/guard.py` | The safety hook |

## Development

```bash
python3 -m unittest discover -v tests
claude plugin validate .
claude --plugin-dir .          # try the plugin from a checkout
```

`tests/test_conventions.py` holds this repository's conventions as tests: scripts
use the standard library only, the "never run a command that can wait forever"
paragraph is the same in every agent and command file that carries it, every subcommand is documented, and the
plugin version is `MAJOR.MINOR.PATCH`. Each failure message says how to fix it. A new
convention belongs there as a test, not in prose alone.

The previous version of Quasar, a Go service that orchestrated agents itself, is
in the git history before this rewrite.
