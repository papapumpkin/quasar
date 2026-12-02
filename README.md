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
dependency order, in parallel where they can, and the finished work lands as a
stack of pull requests, one per phase, each with its proof.

There are four roles:

- **Planner:** holds the context, writes the nebula, and is the only role that
  may change the spec. Its memory lives in the nebula files, so any later session
  can pick it up again.
- **Spec reviewer:** reads each phase cold, before any code is written, and
  reports what a coder couldn't work out from the files alone.
- **Coder:** implements one phase. It keeps its context for the whole phase,
  through every review round.
- **Reviewer:** judges a phase against its criteria. A new one is used for every
  review, seeing only the spec and the diff, so it never anchors on earlier
  rounds.

Everyone except the planner starts with no memory of the planning conversation.
If the spec isn't enough for them, the spec is what gets fixed.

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
```

`/quasar:nebula` studies the code, writes the nebula, has spec reviewers read
each phase cold, and fixes what they couldn't work out. `/quasar:run` executes it
without stopping for approval and opens the pull request. Run it again to resume
an interrupted nebula.

`/quasar:show` opens the whole nebula in your browser as one page, written for
you first. It opens on an overview: what the nebula is for, a status chip for each
phase with what it depends on, and a "Needs you" list that shows only what needs
you (approving, `validate` errors, open comments, spec defects). Each phase is a
card with its goal, its Done when items, its latest review with pass and fail
marks, and its proof results. Everything written for the agents (background,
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
you can catch up between visits.

The page is served from your own machine by `quasar.py`, so it needs no account
and works with any agent, or none:

```bash
quasar.py view <name>                       # open the page (stops itself when idle)
quasar.py comments <name>                   # print the open comments
quasar.py comments <name> --reply c2 "Split into two criteria." --resolve c2
quasar.py render <name>                     # the whole nebula as plain Markdown, for agents
quasar.py findings [<name> ...] [--json]    # what reviewers rejected, and the first-review pass rate
quasar.py judge-probe                       # check the fast judge's decision model answers correctly
quasar.py judge <name> <phase> <sha> [--notes FILE]   # record the fast judge's shadow verdict
```

## How a run works

1. The scheduler lists the phases whose dependencies have passed and starts each
   one in its own git worktree, on a branch off `quasar/<nebula>`.
2. **The quasar loop** for each phase:
   - the coder implements, commits and runs the phase's checks until they pass;
   - the checks and then the phase's **proof** commands run in a clean checkout of
     that exact commit. The proof output is captured as evidence that the phase
     works (not just that nothing broke);
   - a new reviewer judges each "Done when" item and the proof against the code;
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
3. A coder that finds a criterion contradictory or impossible reports a
   **spec defect** instead of working around it. The planner fixes the spec,
   records why, and the phase continues. Coders can't change their own criteria:
   the scheduler refuses to run checks after the phase file, or anything in
   `nebula.md` except its decision log, changes underneath it.
4. When every phase has passed, one more reviewer checks the whole change
   against the nebula's goal. Problems become new fix-up phases.
5. Not every phase's code belongs in version control. A phase marked
   `lands: false` (a one-off migration script, a smoke test against a live
   system, a dry run) goes through the same loop and review, but its commits stay
   on a local branch and never merge. Its proof is shown in the pull request of
   the phase it tested.
6. The work is opened as **stacked pull requests**: one per phase, each built on
   the one before, in the order the phases landed. Each PR shows its phase's
   goal, criteria and proof. Set `pr: single` in `nebula.md` for one PR instead.

## Where things live

Nebulas are kept out of your repository, under `~/.quasar/<repo>-<hash>/<nebula>/`
(set `QUASAR_HOME` to move it):

```
nebula.md        goal, background, constraints, checks, decision log
phases/*.md      one file per phase: goal, context, contracts, done when, out of scope
state.json       phase status, commits and handoff notes (written by the scheduler)
proofs/*.md      each phase's captured proof output
reviews/*.md     each phase's latest reviewer report, with its verdict
reviews/<phase>/ every review round of the phase, kept as 001.md, 002.md, ...
comments.json    review comments from `quasar.py view`
worktrees/       one worktree per running phase
checkouts/       temporary clean checkouts for checks and proof
```

The format is documented in [`skills/nebula/FORMAT.md`](skills/nebula/FORMAT.md).

## Safety

A `PreToolUse` hook guards every shell command that runs in, or points into,
`QUASAR_HOME`. It blocks `git push` (also `git -C <dir> push`), `gh pr create`,
`gh pr merge`, `git update-ref`, `git branch` with `-d`, `-D`, `--delete`, `-m`,
`-M`, `--move`, `-f` or `--force`, `git worktree remove`, `prune` or `move`, and
`--no-verify` on any git command. Text in quotes and heredoc bodies is ignored,
so a commit message can mention these. Only the scheduler pushes, and only
`quasar/` branches, from your repository. Commands outside `QUASAR_HOME` are
untouched, so the plugin doesn't change git in your other sessions.

The script records a hash of each phase's proof and refuses to record a passing
review, land the phase or put it in a pull request if the file was edited.

Setup, check and proof commands get no input and have a time limit: 600 seconds
each, or `timeout:` in `nebula.md`. The script can't tell whether a reviewer really
gave an approval; the scheduler's instructions cover that.

**These protections catch mistakes; they are not a sandbox.** Agents run with your
permissions. The hook doesn't look inside `bash -c "..."`, `eval` or `$(...)`,
at git options other than `-C` before the subcommand (`git -c k=v push`,
`git --git-dir=... push`), or at bundled short flags (`git branch -Df x`).
Scripts and git aliases can get around it too, and an agent that
edits `state.json` can get around the script's checks. Use a container or
restricted account for code you don't trust. Proof output goes into pull requests,
so it must not contain secrets.

## Plugin contents

| Part | What it does |
| --- | --- |
| `skills/nebula` | Planner: plans a nebula, runs the spec review, fixes spec defects |
| `skills/run` | Scheduler: runs the quasar loops, final review and pull request |
| `skills/show` | Opens a nebula as a page to read and comment on, and applies the comments |
| `agents/coder.md` | Coder for one phase |
| `agents/reviewer.md` | Fresh reviewer for a phase or the whole nebula |
| `agents/spec-reviewer.md` | Fresh reviewer for the spec, before any code |
| `scripts/quasar.py` | Deterministic bookkeeping: validation, dependency order, worktrees, checks, reviews, landing, the review page |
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
paragraph is the same in all four files that carry it, every subcommand is documented, and the
plugin version is `MAJOR.MINOR.PATCH`. Each failure message says how to fix it. A new
convention belongs there as a test, not in prose alone.

The previous version of Quasar, a Go service that orchestrated agents itself, is
in the git history before this rewrite.
