# Nebula format

A nebula is a folder outside the repository, at
`$QUASAR_HOME/<repo>-<hash>/<nebula-name>/` (`QUASAR_HOME` defaults to `~/.quasar`).
`quasar.py dir <name>` prints it and creates it.

```
<nebula-name>/
  nebula.md          the planner's memory: request, goal, background, constraints, decisions
  phases/
    01-<id>.md       one file per phase; the number only orders the listing
    02-<id>.md
  state.json         written by quasar.py only; never edit it by hand
  proofs/<id>.md     each phase's captured proof, written by quasar.py check
  proofs/<id>/checks/ the proof of every successful check (001.md, 002.md, ...), kept
                     by quasar.py check and never overwritten
  proofs/<id>/       the previous attempt's proof after a restart, kept as <restart>.md
  reviews/<id>.md    each phase's latest reviewer report, written by quasar.py review
  reviews/<id>/      every review round of the phase (001.md, 002.md, ...), read by quasar.py findings
  defects/<id>/      every SPEC-DEFECT report of the phase (001.md, 002.md, ...), kept by quasar.py set
  judgements/<phase>.jsonl
                     the fast judge's shadow verdicts and the reviewer's verdicts, one JSON
                     line each, written by quasar.py judge and review
  ledger.jsonl       the run's events (start, check, review, land, set, agent), one JSON
                     line each, appended by quasar.py; it stays local
  comments.json      review comments, written by quasar.py view and comments
  worktrees/         one git worktree per running phase, managed by quasar.py
  checkouts/         temporary clean checkouts used by quasar.py check
```

This guide is complete: you don't need to read `quasar.py` to write a nebula.

## Frontmatter

Frontmatter is a small YAML subset: `key: value`, `key: [a, b]`, and `key:`
followed by `  - item` lines. Every value fits on one line.

- **Commands:** write each one unquoted on its own `- ` line. Everything after
  `- ` is used exactly as written, including `#`, `:`, backslashes and quotes.
- **The one exception:** if an item starts and ends with the same kind of quote,
  that outer pair is removed. So `"my tool" --name "x"` would break. Wrap the whole
  item in single quotes, and double any single quotes inside it:
  `- '"my tool" --name "x"'`. Inside an outer pair of double quotes, only `\"` is
  an escape.
- **Comments:** a line starting with `#` is a comment. After an unquoted
  `key: value`, ` #` starts one too, but not after a `- ` item.
- **Inline lists** (`[a, b]`) are for simple values such as phase ids. Use `- `
  lines for commands.

## How commands run

- Each command runs separately with `bash -c`, from the top of the checkout, so
  `cd` and variables don't carry over to the next one. Files do.
- Output and errors are recorded together. There is no input: anything that
  reads it gets end-of-file. Color is turned off.
- Each command may take up to `timeout` seconds (600 by default). After that, it
  fails and everything in its process group is killed. Background processes are
  also killed when their command ends, so start and use a server in one command.
- A command passes only if it exits 0. To check for an expected failure, test its
  status: `tool bad-input; test $? -eq 2`. Also check its output, because other
  mistakes can give the same status (`python3 missing.py` also exits 2). In proof,
  print the status: `tool bad-input; echo "exit status $?"`.
- A pipeline's status is its last command's, so `tool | tail` passes when `tool`
  fails, unless the command starts with `set -o pipefail;`.
- `$QUASAR_PHASE_START` is the full id of the commit the phase started from:
  where it left the nebula branch, set by quasar, never by the coder. That commit
  and every commit after it are in the repository the command runs in, so a check
  can compare start and finish. `git diff --quiet "$QUASAR_PHASE_START" HEAD --
  <paths>` fails when the phase changed those paths, and a command can measure the
  start in `git worktree add --detach <dir> "$QUASAR_PHASE_START"` (remove the
  worktree afterwards) and compare it with the same measurement on `HEAD`. In the
  sandbox runtime only the exit status and the proof's `<label> pass` rows reach
  quasar, and each command stops after 900 seconds, so a before and after
  comparison counts only through a check's status or a label row printed when it
  succeeds.

### Lint

`quasar.py validate` lints the `checks:` and `proof:` commands and prints each
weakness it finds as a warning,
`<file>: <checks|proof> <n>: lint <rule>: <what is wrong> → <the fix>`.
Warnings never fail validation; they also show on the review page.

- `cannot-fail`: a check ends in `|| true`, `|| exit 0`, `|| echo ...`, `; true`
  or the like, so it passes whatever happens.
- `unpiped-status`: a pipeline ends in a filter such as `tail`, `head` or `wc`,
  and the command doesn't use `pipefail`.
- `short-pattern`: a check greps for a pattern shorter than 15 characters,
  which can match text the change didn't write.
- `only-negative`: every part of a phase check asserts absence (`! grep ...`,
  `test ! -e ...`), so a phase that did nothing passes it. Nebula checks, often
  guards, are exempt.
- `silent-proof`: a proof sends its standard output to `/dev/null`.

When a command is right as it is, end it with the shell comment
`# quasar-lint: allow <rule>[,<rule>...]` and give the reason in the phase or
Decisions; bash ignores the comment, and the rules it names stop warning. It
must end a `- ` list item, inside the quotes when the item is quoted. A
`key: value` or inline `[...]` value loses it, because ` #` starts a
frontmatter comment there.

## How phases merge

Phases land one at a time, by fast-forward. If another phase landed first, the
coder rebases, fixes any conflicts and reruns the checks. The checks always run
again; the approval carries over only if the phase's changed lines are identical
to the approved ones, even when another phase edited the lines next to them.
Otherwise it needs a new review. Parallel phases may edit the same file, so you don't need to
rehearse merges. If they'd edit the same lines, give each its own area or add a
`depends_on`. Word criteria about what changed in terms of "this phase's diff",
because after a rebase the file also contains other phases' work.

## nebula.md

```markdown
---
title: Make the loop testable
base: main                # optional; defaults to the branch checked out when the run starts
pr: stacked               # optional; stacked (one PR per phase, the default when absent), single (one PR) or none (no PR)
setup:                    # optional; prepares each clean checkout, e.g. installs dependencies
  - go mod download
timeout: 600              # optional; seconds allowed for each command
checks:                   # optional; run after every phase, from the checkout root
  - go vet ./...
  - go test ./...
---
## Request
> (2026-12-01, the user) the loop cant be tested without a real terminal, fix that

## Goal
What the finished work achieves and why it matters. One or two paragraphs.

## Background
What a newcomer needs to know about the code and the situation: the relevant
packages, existing patterns to follow, how to build and test, known traps.

## Constraints
Rules every phase must respect (public API stays stable, no new dependencies, ...).

## Out of scope
Work that is deliberately not part of this nebula.

## Decisions worth reviewing
- **Keep one log line per loop event**
  - Assumed: the printer writes the same lines as today, one per event.
  - Why: two scripts in `tools/` parse that output.
  - Instead: structured JSON lines, which are easier to test.
  - To reverse: one criterion now; after the run, a small change plus both scripts.

## Decisions
Append-only log. Each entry: the decision, why, and what was ruled out.
- 2026-12-01: Use an interface rather than a function field, because the loop
  calls five printer methods. Ruled out: a global logger.
- 2026-12-01: Keep one log line per loop event, because two scripts parse them.
  Ruled out: JSON lines.
```

Only `## Goal` is required; `## Request` is optional and comes first (see
"Request" below), and so is `## Decisions worth reviewing` (see its section
below). `quasar.py check` makes a temporary checkout of the phase's
exact commit, then runs `setup:`, the checks and the proof there.
Untracked and ignored files from the phase worktree (`node_modules`, `.venv`,
`.env`, build output) are not in it, so `setup:` must create whatever the commands
need. Submodules need a setup command too. Every command must exit 0, leave
tracked files unchanged and need no interactive input. Only `setup:` should use
the network.

Once a phase starts, everything in `nebula.md` except `## Decisions` and
`## Decisions worth reviewing`, the Request included, is fixed for it, just like
its phase file. After a deliberate fix, the
planner runs `quasar.py start` again for each running phase. That clears the phase's earlier
check and approval, and restarts its count of failed reviews.

### Request

`## Request` holds the words that asked for the work, from whoever asked: the
user, a ticket or thread, or the dreamer's `Harden:` items for a hardening
nebula. Each is a Markdown blockquote, quoted exactly as written, never
paraphrased or corrected, and labelled with its date and source:
`(2026-12-02, the user)`, `(2026-12-02, ticket ABC-12)`,
`(2026-12-02, dreamer Harden item)`, or `(2026-12-02, idea I3)` for a nebula
planned from a stored idea in the lessons file's `## Ideas`; the dreamer reads
the `idea I<n>` source to retire that idea once the nebula has every phase
passed. Add later messages that change the request
during planning the same way. The only edit allowed is removing a credential or
secret, marked in place as `[removed: <what>]`.

The Request is evidence of intent, not the spec. It may be short, vague, badly
written or wrong in its details; the Goal and the criteria are the planner's
reading of it. Wherever it is ambiguous or read a particular way, a Decisions
entry says how and why (`Request: "make it faster" read as the p95 of check,
because ...`). Agents weigh the Request together with those Decisions, never
against them.

Who reads it:

- The **planner** writes it when planning a new nebula.
- **Spec reviewers** compare the spec with it and report as gaps: anything asked
  for that no phase does and Decisions doesn't rule out, work no one asked for
  that Decisions doesn't explain, and any part that could reasonably be read
  more than one way with no Decisions entry choosing a reading.
- **Coders** read it as intent; the phase's criteria still decide. A criterion
  that contradicts it on a point no Decisions entry settles is a spec defect; a
  vague or loosely worded request is not.
- The **final nebula-mode reviewer** checks that the finished work does what was
  asked, as Decisions reads it.
- The **review page** shows it in a section of its own on the Overview tab, below
  Needs you.

Phase reviewers and the fast judge judge only a phase's written criteria and
never use it. It may hold private context, so it never goes into a pull request
body or a proof: don't copy its words into a phase's Goal, Done when or
Contracts (they go into the phase's pull request) or into a proof command's
output.

### Decisions worth reviewing

`## Decisions worth reviewing` is optional. It holds the few choices the planner
made for the person that they might want to overturn, so they don't have to find
them in the log. The review page shows it first, under the title and the graph.
Each entry is a top-level `- ` bullet with exactly these four labelled lines, each
value on one line:

```markdown
## Decisions worth reviewing
- **<the decision>**
  - Assumed: <what the planner chose>
  - Why: <the evidence or reason>
  - Instead: <the main alternative>
  - To reverse: <what changing it costs, now and after the run>
```

- **What qualifies.** All three hold: it changes what the person gets, what it
  costs or what is hard to undo; a sensible person might choose otherwise; and
  neither their words nor the repository settles it. Leave out routine entries
  (PR shape, applied lessons, naming).
- **At most five entries.** When nothing qualifies, leave the section out rather
  than pad it. `validate` warns about more than five entries, an entry with a
  labelled line missing or empty, and a section with no entries. None of these
  stops a run.
- **Also log each entry in `## Decisions`.** That stays the place agents look for
  what is settled; they don't rely on this section, and it goes into no pull
  request body.
- **Keep it current.** A choice made mid-run, such as while fixing a spec defect,
  gets an entry when it qualifies. Once the person confirms or overturns an entry,
  the planner removes it and records the outcome in `## Decisions`.

## Phase file

```markdown
---
id: extract-ui-interface          # lowercase letters, digits, '-'; unique
title: Loop depends on a UI interface
depends_on: []                    # ids of phases whose work this one needs
lands: true                       # optional; false for throwaway work (see "What lands")
checks:                           # optional; phase-specific commands
  - go test ./internal/loop/...
proof:                            # required; output that shows the phase working
  - go test -run TestLoopWithFakeUI -v ./internal/loop/
---
## Goal
The outcome and why it matters. Say what, not how.

## Context
Everything a capable engineer who missed the planning conversation needs:
where the relevant code lives, the patterns already in use, decisions that
apply, pitfalls. Point at files and symbols; do not dictate the edit list.
Name a targeted test command for iteration, one that runs only the tests
covering the phase's change (a package, a test module or a name filter such as
`-k`): the coder runs it while working and leaves the full suite to `quasar check`.

## Contracts
Consumes: interfaces, files or behaviour this phase relies on from its
dependencies, written exactly (signatures, names, paths).
Produces: what this phase must leave for later phases, written just as exactly.
If phase B consumes something, the phase that produces it must be in B's depends_on.

## Done when
- Statements a reviewer can judge true or false by reading the diff and the code.
- Prefer observable outcomes ("Loop has no reference to *ui.Printer") over
  procedures ("refactor runLoop").
- Anything a command can decide belongs in `checks:` instead.

## Out of scope
Nearby work this phase must not do (it belongs to another phase or to no phase).

## Hints
Optional. Ideas the coder may use or ignore.
```

`## Goal`, `## Done when` and at least one `proof:` command are required;
`quasar.py validate` warns when Context, Contracts or Out of scope are missing.

## Proof

Checks answer "did anything break?". Proof answers "does this phase actually do
what it says?", for the reviewer and for whoever reads the pull request.

- Each `proof:` command runs after the checks pass, in the same clean checkout of
  the commit being reviewed. `quasar.py` captures the output into
  `proofs/<id>.md` and records its hash. Approving, merging and writing the PR
  body all fail if that file is later edited. Every successful check also keeps
  a copy in `proofs/<id>/checks/`, so the proof of a rejected commit survives.
- Proof goes into the pull request, which may be public. Never print secrets,
  personal data or the nebula's Request.
- A proof must exit 0 and must not change tracked files.
- Each proof command may print at most 200 lines. A command that prints more
  fails the check. For a large report, select records that demonstrate the
  criterion for every required target and propagate the report producer's exit
  status. Allow room for any test runner output and keep the required evidence
  within the pull request excerpt, which shows up to 60 lines per command.
- Good proof exercises the new behaviour and prints evidence a person can read:
  run the new command or endpoint against sample input, run the new tests
  verbosely, show before/after output, or print a benchmark. Plain `go test ./...`
  proves nothing about this phase specifically.
- One run proves one path. When behaviour has many paths (async or concurrent
  flows, parsers, algorithms), prove it with property-based tests over many
  generated inputs, or a model check of the design, and print their results.
- When a single run is the evidence, capture it from the running program: the
  recorded output of a real session, or for a UI, a screenshot of the state the
  phase changes, with the proof printing where it was saved.
- If the proof needs something to exist (a sample file, a demo script), make
  creating it part of the phase's Done when.
- For a refactor with no new behaviour, prove the behaviour is unchanged: run the
  affected tests verbosely, or show the old and new outputs match.
- When a phase has `checks:`, after they and the proof pass, `quasar.py check`
  runs them (not the nebula's checks) again in a clean checkout of
  `$QUASAR_PHASE_START`, and the proof ends with a section,
  `## Phase checks at the start commit`, listing those that already passed
  there. Such a check doesn't test the phase's change: the reviewer accepts it
  as a guard when the phase says it is one, and otherwise treats it as too weak.
  It never fails a check. The sandbox runtime skips it, and `check` prints a
  `note:` line saying so.


### Compact proof for a multi-target report

Suppose the criterion is that each of three targets passes and reports how many
samples it checked. This synthetic producer writes progress and result records
to `demo-report.txt` in the clean checkout. The full report stays in that file
for inspection during the check. The pull request excerpt needs the result
record for each target, with its status and sample count.

```sh
python3 - "${DEMO_REPORT_EXIT:-0}" > demo-report.txt <<'PYTHON' &&
import sys

for target, samples in (("alpha", 71), ("beta", 72), ("gamma", 73)):
    for sample in range(1, samples + 1):
        print(f"DETAIL {target} sample={sample}")
    print(f"RESULT {target} pass samples={samples}")

# Simulate a producer error even after all result records have been written.
sys.exit(int(sys.argv[1]))
PYTHON
awk '$1 == "RESULT"' demo-report.txt
```

The report has 219 lines. Selecting records by type keeps three lines, including
the last target's result. The shell runs the selector only if the producer
succeeds, so a producer failure fails the proof even if the file contains all
three result records. Set `DEMO_REPORT_EXIT=7` in the environment to try that path.

## What lands

Only permanent parts of the codebase belong in version control. By default a
phase lands: its commits merge into the nebula branch and go into a pull request.
Set `lands: false` on a phase whose code is throwaway and whose value is its
result: a one-off migration or backfill script, a smoke test against a live
system, a dry run, a benchmark run, an investigation.

- A phase with `lands: false` runs the same loop: a coder, the checks, the
  proof and a fresh reviewer judging its Done when. Its proof is the deliverable,
  so make the proof show the result plainly.
- When it passes, the nebula branch doesn't move. The phase's commits stay on
  its own local branch, which is never pushed and is deleted by `clean --all`.
  Its proof is shown in the pull request of the phase it depends on.
- A phase that depends on it starts once it has passed and gets its handoff
  note, but none of its files: any file a later phase needs must come from a
  phase that lands.
- It never rebases, so its proof describes the nebula branch as it was when the
  phase started. Make it depend on every phase whose work it exercises.
- Tests and scripts the project will keep running (unit tests, a smoke test
  wired into CI, a migration the repository's tooling replays) are permanent:
  they land, in the phase whose behaviour they cover.
- In a phase that lands, name any scratch files the work needs in Out of scope
  ("this phase's diff adds no one-off scripts"), so the reviewer holds the line.

## Sizing and dependencies

- A phase is one coherent, reviewable change: roughly one pull request's worth.
  Splitting finer makes each coder re-learn the codebase; coarser makes review
  unreliable.
- Add a `depends_on` edge only when a phase consumes something another produces,
  or would conflict heavily with it. Independent phases run in parallel.
- A coder never edits its phase file. If the spec is wrong, the coder reports a
  spec defect and the planner fixes the spec.
