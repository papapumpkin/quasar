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

### Host dependencies

Quasar requires macOS or Linux, Git, Python 3 (standard library only), and the
agent host you use to run the plugin. Use your system packages, a package manager
such as Homebrew, or the tools' official distributions. Reuse working
installations on your `PATH`. GitHub CLI (`gh`) is optional and enables automatic
pull request creation.

- `QUASAR_CODER_RUNTIME=trusted` is the default. It uses the existing host
  workflow and needs no Docker Sandboxes installation.
- `QUASAR_CODER_RUNTIME=sbx` selects the isolated Codex pilot on Apple silicon.
  Install the supported Docker Sandboxes CLI (`sbx`) and run `sbx login` once on
  the host to authenticate with Docker. Docker provides package-manager and
  manual installation options. [Install Docker Sandboxes](https://docs.docker.com/ai/sandboxes/install/)

From the scheduler's shell, run the dependency check from the installed plugin.
Set `QUASAR_CODER_RUNTIME=sbx` in that environment to check the isolated setup.

```bash
python3 <plugin-root>/scripts/quasar.py dependency-preflight
```

This checks whether required tools respond to their version commands and reports
optional GitHub CLI availability. It does not install packages or start a sandbox. For actual versions, run
`python3 --version`, `git --version`, your host CLI's version command, and,
where installed, `gh --version` and `sbx version`.

### Codex

Quasar also runs in OpenAI's Codex CLI, with Codex's models and subagents and the
same skills. Install it the same way:

```bash
codex plugin marketplace add papapumpkin/quasar
codex plugin add quasar@quasar
```

Codex doesn't load a plugin's agent prompts, so write them as Codex custom agents
(`quasar-<role>`) once, from the installed copy. `codex plugin list` shows the
installed `<version>` (`codex plugin add --json` prints the whole path as
`installedPath`):

```bash
python3 "${CODEX_HOME:-$HOME/.codex}/plugins/cache/quasar/quasar/<version>/scripts/quasar.py" codex-agents
```

Run it again from the new version's folder after every plugin update.

From inside the target repository, verify the installed agent files and write
access to the repository's Quasar state location, including any `QUASAR_HOME`
override:

```bash
python3 "${CODEX_HOME:-$HOME/.codex}/plugins/cache/quasar/quasar/<version>/scripts/quasar.py" codex-preflight
```

Check live Codex roles, hook trust, Git metadata writes and remote access separately.

Trust the plugin's hooks: Codex silently skips them until you do, and until then
the [safety](#safety) guard does not protect Codex runs. Start `codex` and accept
its offer to trust the plugin's hooks, again after every plugin update (trust
covers the plugin's exact content). A single `codex exec` run can use
`--dangerously-bypass-hook-trust` instead.

A run creates worktrees and commits in `~/.quasar` and uses the network, which
Codex's `workspace-write` sandbox doesn't allow by default. Allow it with the `workspace-write` sandbox,
network access and two writable roots, `~/.quasar` and your repository's `.git`
(Codex keeps `.git` read-only even inside the workspace), in
`${CODEX_HOME:-~/.codex}/config.toml`:

```toml
sandbox_mode = "workspace-write"

[sandbox_workspace_write]
network_access = true
writable_roots = ["/Users/you/.quasar", "/path/to/repo/.git"]
```

or per run with `codex exec --sandbox workspace-write -c
sandbox_workspace_write.network_access=true --add-dir "$HOME/.quasar" --add-dir
"$PWD/.git" ...` from the repository. Whether `gh` can use its stored login inside
the sandbox is untested. Invoke the skills with a dollar sign: `$quasar:nebula
...`, `$quasar:run <name>`. [`hosts/codex.md`](hosts/codex.md) says how the
skills spawn, resume and wait for agents there.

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

When the planner validates a nebula (`quasar.py validate`), it also lints the
`checks:` and `proof:` commands for weaknesses visible in their text:
`cannot-fail` (a check ending in `|| true`, `; exit 0`, `|| echo ...` and the
like), `unpiped-status` (a pipeline ending in `tail`, `head`, `wc` or another
filter without `set -o pipefail`, so its status ignores the command feeding it),
`short-pattern` (a check's `grep` pattern shorter than 15 characters),
`only-negative` (a phase check whose every part asserts absence, which a phase
that did nothing passes) and `silent-proof` (a proof sending its standard output
to `/dev/null`). Findings are warnings, never errors: validation still passes, and
they show on the review page with the other warnings. To keep a command as it is,
end it with the shell comment `# quasar-lint: allow <rule>[,<rule>...]` (in a
`- ` list item, inside the quotes if the item is quoted); it silences only the
rules it names.

`/quasar:show` opens the whole nebula in your browser as one page, written for
you first. It opens on an overview: the title and a status chip for each phase
with what it depends on, then "Decisions worth reviewing", when there are any: the
few choices the planner made for you that you might want to overturn, each with
what it assumed, why, the alternative and what reversing it costs. The planner
lists the same ones when it hands the nebula over, and nothing waits for your
answer. Next come a "Needs you" list that shows only what needs you (approving,
`validate` errors, open comments, spec defects, with the coder's full report when
one was kept), what was asked (its Request, when it has one) and what the nebula
is for. Each phase is a
card with its goal, its Done when items, its latest review with pass and fail
marks, the fast judge's latest shadow verdict (when you recorded one) and whether
it agrees with the reviewer, and its proof results. Everything written for the agents (background,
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
quasar.py studio start                      # the nebulas of several projects on one page (see Studio)
quasar.py comments <name>                   # print the open comments
quasar.py comments <name> --reply c2 "Split into two criteria." --resolve c2
quasar.py render <name>                     # the whole nebula as plain Markdown, for agents
quasar.py findings [<name> ...] [--json]    # what reviewers rejected, and the first-review pass rate
quasar.py signals [<name> ...] [--json]     # what past nebulas teach: comments, findings, failed checks, outcomes, time, tokens, friction
quasar.py land <name> <phase> <sha> [--note TEXT] [--friction TEXT]   # pass a reviewed phase, keeping the coder's handoff and friction
quasar.py lessons [--all] [--why]           # the repository's lessons, for the planner (--all: watch list and ideas too; --why: each entry's why line, for the dreamer)
quasar.py lessons --check [FILE]            # check the lessons file; --path prints where it lives
quasar.py judge-setup [--dry-run] [--enable] [--home DIR] # install, start and configure the fast judge's local model (opt-in)
quasar.py judge-stop [--home DIR]           # unload it, and stop its server if judge-setup started it
quasar.py judge-probe                       # check the fast judge's decision model answers correctly
quasar.py judge <name> <phase> <sha> [--notes FILE] [--profile PROFILE]   # record the fast judge's shadow verdict
quasar.py judge-report <name> [--all] [--json]        # compare the fast judge with the reviewer
quasar.py agent <name> <phase|-> <role> <agent-id>    # record an agent and its transcript in the ledger
quasar.py context <name> <phase> [--json]   # how full the phase's coder's context is, from its transcript
quasar.py next <name> [--json]              # the scheduler's due actions, each with its command
quasar.py ready <name>                      # the phases whose dependencies have all passed
quasar.py codex-agents [--out DIR] [--check]   # write the agents as Codex custom agents (--check: are they up to date?)
quasar.py dependency-preflight                # check host tools for the selected coder runtime
quasar.py codex-preflight                     # check host tools, agent files and state access
```

`quasar.py codex-agents` is for running quasar under OpenAI Codex, which does
not load a plugin's `agents/*.md`. It writes each agent as a Codex custom agent,
`quasar-<role>.toml`, into `DIR` (default `$CODEX_HOME/agents`, else
`~/.codex/agents`), so skills can spawn agent type `quasar-<role>`. Run it again
after updating the plugin: it rewrites the files it made, removes those whose
role is gone, and refuses, writing nothing, if a `quasar-<role>.toml` there is
not its own. `--check` writes nothing and exits 1 if any file is missing,
different, not its own or left over.

`quasar.py next` reads the nebula's phase files and its ledger and prints the
actions the scheduler should take now, one line each with the command to run or
what to tell an agent: start a phase, wait for its coder, review or land a
commit, send findings back, ask for a rebase, fix a spec, or start the final
review. It decides from the ledger alone, so a ledger prefix replays exactly,
and reports `check-state` for any phase whose `state.json` status disagrees.
`--json` prints every action, done and blocked phases included. It only reads.
The run skill runs it at the start of a run and after every recorded event, and
does what it prints.

`quasar.py context` reads the transcript of the phase's latest coder recorded
with `quasar.py agent`: the path the ledger recorded, or, when that is null or
the file is gone, a search under `$CLAUDE_CONFIG_DIR` (default `~/.claude`). It
prints one line, such as `context: 84213 tokens at the last request; tool
results 41 (212k), repeated 3 (9.8k), largest 31k from Read`: the input,
cache-creation and cache-read tokens of the transcript's last request (each
request counted once, its last line's usage winning), then the tool results by
count and size in characters, those that repeat an earlier call's result, and
the largest with its tool. With no usage the tokens are `unknown`; with no tool
results the line ends at `tool results 0`; with no coder recorded or no
transcript found it prints `context: unknown (<why>)`. The run skill adds this
line when it sends a live coder findings or a rebase request. `--json` prints
one object with the keys `phase`, `agent_id`, `transcript` (the path read),
`unknown` (the reason, else `null`), `tokens`, `tool_results`,
`tool_result_chars`, `repeated`, `repeated_chars`, `largest_chars` and
`largest_tool`, each `null` when not known. It reads only and exits 0, or 1 on
an unknown nebula or phase.

`quasar.py signals` gathers what the repository's nebulas can teach, from their
files and git: your comments and the Decisions, review findings with their
`Catch:` tags, failed checks, rebases and spec defects, phases that went clean,
the first-review pass rate, and what became of each landed phase on the base
branch (merged, reverted, or patched by later commits). It only reads.

Signals also point to the raw files behind each signal, so the agent reading
them can open and grep the real records instead of a summary. Each finding line
ends with its review round file, relative to the nebula's folder
(`reviews/<phase>/<NNN>.md`), and each phase with records gets one
`  - evidence:` line: how many review rounds are in `reviews/<phase>/`, how many
spec-defect reports in `defects/<phase>/`, and its diff range
(`<start_sha>..<commit>`). `--json` gives every phase an `evidence` object with
absolute paths: the nebula `folder`, each round's file, verdict, sha and
reviewer (agent id and transcript, matched by ledger order), the coders'
transcripts, the defect reports and the diff range; every finding gains its
round `file` and every failed check the commits it failed at (`shas`). The
nebula folders sit beside the lessons file (`quasar.py lessons --path`).

Signals also report review health per prompt version: under each plugin
`version` and `config_hash` that `review` events were recorded with, how many
review rounds passed and how many phases passed their first review
(`totals.by_version` in `--json`, a `Review health:` section in the markdown). A
version is flagged with `skew: pass` or `skew: fail` when it has at least 10
rounds and more than 80% of them have that verdict: a reviewer that passes almost
everything may face easy work or may have stopped discriminating, so check the
outcomes before trusting the rate. Lesson outcomes (`lesson_outcomes`, a
`Lesson outcomes:` section) compare, for each lesson a nebula's Decisions record
as `Applied lesson L<n>: ...` (optionally after a `YYYY-MM-DD: ` date), the
nebulas that applied it with those that didn't and started, by their earliest
ledger `ts` (`started`), at or after the first of them: phases reviewed, first
reviews passed and failed reviews. Other phrasings aren't counted, so the
applications are a floor.

Signals also report what each run cost. A phase's time is wall time, from its
first `start` to the `land` that passed it; a nebula's runs from its first phase
start to its last phase pass. Tokens are summed over the agents recorded with
`quasar.py agent`, read from their transcripts and counted once per API request
(Claude Code repeats a request's usage over several lines). The total includes
cache reads, which are most of the volume, and output tokens are shown beside
it. Each agent also shows its own tokens and the time its transcript spans;
agents run in parallel, so those times aren't added up. The last line gives the
totals and the median phase time. Signals don't count the scheduler's own
tokens (your main session) and don't price anything: tokens, not money. A value
that wasn't recorded, such as an agent without a transcript or a phase that
hasn't passed, is shown as unknown (`null` in `--json`), never estimated.

Each phase also shows the coder's friction, kept by `land --friction`, on a
`  - friction: <text>` line under the phase (`friction` in `--json`, `null` when
none was kept or the coder said `none`).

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

## Studio

Quasar Studio is a small web application for the nebulas of several repositories, served
by `quasar.py` from your own machine, on a desktop or a phone. Its inbox shows what needs
you, what stopped, what is running and what finished since you last looked; what can wait
can be set aside until there is something new about it. A second list has every nebula with
its stage. The page keeps itself current. Quasar works the same without it.
[`docs/studio.md`](docs/studio.md) is its guide: starting it, using it from a phone, security,
recovery, removing it, its limits and what was checked.

Planning stays in your terminal, in Rex. **New nebula** starts Claude Code or
Codex in a new Rex session of a project, or attaches a session you already have. When the agent
creates a nebula, Studio links it to that session and opens its plan. To get back to the terminal
with one tap, on a phone too, copy the session's link in Rex once (*Copy Session Link*) and paste
it in the session panel. On a desktop, *Open companion window* gives a narrow Studio to put beside
Rex. Studio never types into a terminal and never ends a session.

**Plan** follows the nebula as the agent writes it. **Changes** shows, section by section, what
is different from the version you last marked as reviewed or approved, also when no page was open
meanwhile. A comment remembers the version it was made on and says when the plan has moved on;
your agent gets it like one from `quasar view`. **Approve plan** approves the version on the page
and nothing else: it is refused when the plan changed in between, and it never starts a run.

**Run** starts an approved plan when you say so. If your agent waits in `quasar view`, Studio hands
the run over to it, once; otherwise you get the command to paste in its session. The screen says
"Running" only when a phase has started. It then shows how the phases depend on each other and what
each waits for. **Evidence** puts a phase's checks beside its review, with the reviewer's words
on each criterion, and keeps every earlier round, report and proof readable. Studio runs no check
or review itself. When a phase needs a decision, you give it in the terminal.

```bash
quasar.py studio start                      # start the server unless it runs, and open a signed-in page
quasar.py studio start --port 47900         # use this port from now on (the first is 47800)
quasar.py studio start --no-open            # print the sign-in link instead (--foreground: serve from this terminal)
quasar.py studio add [PATH] [--label TEXT]  # show a repository's nebulas (default: the current one)
quasar.py studio projects                   # the projects shown, each with its id
quasar.py studio remove <project>           # stop showing one; its nebulas stay
quasar.py studio link                       # a new sign-in link, for another browser
quasar.py studio status                     # does it run, and where?
quasar.py studio sign-out                   # sign every browser out
quasar.py studio stop
quasar.py studio uninstall [--yes]          # list Studio's own files, or stop it and delete them
```

The server listens on 127.0.0.1 only and runs until you stop it. Each browser signs
in once with a link that works for 10 minutes and one use; it stays signed in until
30 days pass without a visit. To reach Studio from a phone, put an HTTPS proxy of
yours in front of the port, such as `tailscale serve`, and tell Studio its address:
`quasar.py studio origin https://studio.example.net` (`--clear` removes it). `link`
then prints a link for that address too.

A browser sends the cookies of `127.0.0.1` to every port of that address. So another
local server you open in the same browser could see Studio's cookie and use it: only
open local servers you trust, or sign out of Studio.

Studio keeps its settings, sign-ins, session links, plan versions, run handovers and log in `$QUASAR_HOME/studio/` (default
`~/.quasar/studio/`), readable only by you. `uninstall --yes` deletes that folder and
nothing else.

## How a run works

1. The scheduler follows `quasar.py next`: it runs it at the start and after every
   recorded event, and does the actions it prints. The script, not the scheduler's
   reading of the skill, decides what is due: which phases start, when a commit is
   reviewed or landed, when findings go back or a coder rebases, and when the review
   cap or the final review is reached. Each phase whose dependencies have passed
   starts in its own git worktree, on a branch off `quasar/<nebula>`.
2. **The quasar loop** for each phase:
   - the coder implements, commits and runs the phase's checks until they pass;
   - the checks and then the phase's **proof** commands run in a clean checkout of
     that exact commit. The proof output is captured as evidence that the phase
     works (not just that nothing broke). A proof command that prints more than
     200 lines fails the check, so its result is never cut off: filter the output
     in the command. Every setup, check and proof command sees
     `$QUASAR_PHASE_START`, the commit the phase started from (where it left
     `quasar/<nebula>`), which `check` computes on the host and records as the
     phase's `start_sha` (`quasar.py status <nebula> --json` shows it). That commit
     and the ones after it are present wherever the commands run, sandbox guest
     included, so a check can diff start and finish (`git diff --quiet
     "$QUASAR_PHASE_START" HEAD -- <paths>`) or measure both. Once everything
     passes, `check` also runs the phase's own checks at that start commit, and the
     proof ends by listing those that already passed there: a check that passed
     before the phase changed anything does not test the change (though it may be a
     useful guard), and the reviewer sees that plainly. This only informs, it never
     fails a check, and the sandbox runtime skips it;
   - a new reviewer judges each "Done when" item and the proof against the code;
   - the scheduler records every verdict with `quasar.py review`. A failing review
     goes back to the same coder, which keeps its context, together with the
     nebula's Constraints. When the same Done when item fails in two reviews in a
     row under one spec, `next` reports `repeat-fail`: the scheduler checks the spec
     as the planner and, if the spec is right, hands both reviews' findings to a
     replacement coder with fresh context. After 5 failed reviews `next` reports
     the review cap, and the scheduler checks whether the spec is at fault, fixes
     it or marks the phase a spec defect;
   - once a review passes, `quasar.py land` fast-forwards `quasar/<nebula>` to the
     approved commit. Any other commit is refused. If another phase got there
     first, `next` asks the coder to rebase and check again. The approval carries over
     only if the phase's changed lines are identical (unchanged lines around them,
     such as another phase's edit nearby, don't count); otherwise, `land` refuses
     and `next` asks for a new review. A successful `land` retains the phase
     worktree and prints its path, including for phases that pass without landing.
     Once the pull requests are open, the run removes the worktrees with
     `quasar.py clean <nebula>`, keeping every branch.
   - every coder report ends with a `Friction:` line: what made the phase harder
     or slower than it needed to be over the whole phase (slow or flaky checks,
     missing or wrong context, confusing commands or errors, workarounds), or
     `none`. The scheduler passes it to `quasar.py land <name> <phase> <sha>
     --note "<handoff>" --friction "<friction>"`, which keeps it on the phase in
     `state.json` and on the `land` event that passes it. A later land given
     `--friction` replaces it, and `start` clears it.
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
     failed and how long it took (its `seconds` field, rounded to 0.1 s), which
     phase checks already passed at the start commit (`passed_at_start`), each
     review's round (and, for a phase review recorded with `--report`, the
     numbers `n` of its `[FAIL] D<n>` Criteria lines as `failed_done_when`, `[]`
     when it has none), how each land ended, and which version of quasar's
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
`Catch:` saying how they could be caught. The coders' `Friction:` lines, which
signals show per phase, count as evidence for lessons and ideas worth testing
when the same kind recurs in two or more phases or nebulas, but never for a
check or guidance change, since friction has no `Catch:`. The planner reads the lessons before
planning, records each one it applied in Decisions (`Applied lesson L2: ...`), and
gives the file to the spec reviewers, so later dreams can see whether a lesson
helped.

The dreamer doesn't decide from the summary alone: before it promotes, hardens
or retires on a signal, it opens the raw evidence signals point to (the review
round files, defect reports, diff range, and the reviewer's and coder's
transcripts). It records why each lesson or watched entry exists in a `why:`
line that cites that evidence by reference, and retires an entry only on
evidence: its `refuted if:` observation happened, later evidence contradicts it,
or the code changed. Quiet nebulas alone never retire one. It changes the file
entry by entry, by id, and restates what it learned in its own words.

The dreamer also suggests up to three **ideas worth testing**: changes the
record hints would make runs more accurate, faster or cheaper, each written as a
hypothesis and what an [experiment](#experiments) would compare. They appear in
its report (the `Try:` lines) and in the final message of a run, and are kept in
the repository's lessons file under `## Ideas`, each with an id (`I<n>`), so they
build up run after run and aren't suggested twice. `quasar.py lessons --all`
shows them. Pick one by id whenever you like: a nebula planned from it quotes it
in `## Request` with the source `idea I<n>`, and the dreamer retires the idea
once that nebula has every phase passed. Nothing tests them until you ask.

`/quasar:dream` runs the dreamer on demand. Outcomes reflect your local base
branch, so pull before dreaming to see merges and reverts.

Nothing here needs Claude. Signals and lessons are plain script output and a
plain file: another coding agent can run `quasar.py signals` and
`quasar.py lessons`, follow `agents/dreamer.md` given the repository path and the
path to `quasar.py`, and check the file it writes with `quasar.py lessons --check`.

## Moonshots

Ask the planner for a **moonshot** and it takes one idea (a kept idea `I<n>`, a
`Try:` line or your own words), however reasonable, and turns it up to 11. It
is opt-in: nothing plans or runs one unless you ask, and normal nebulas are
unchanged. The shape is written in the nebula skill ("Moonshot nebulas"):

- **Measure first.** The goal is a number a command prints; when none exists,
  the first phase builds the measurement, and it is kept.
- **Stars and moon.** The planner sets a target far past what seems reasonable
  (the stars) and a floor (the moon), the smallest gain worth keeping. Any real
  gain past the floor is a success: aiming for 100x and getting 5x is a good
  result. Explicit stop rules (target reached, gains stalled past the floor, a
  wall-time budget) say when to stop pushing.
- **Kept attempts.** An attempt is a `lands: false` phase that may throw away
  existing designs. It tries several assigned strategies and keeps every
  approach on its branch, failures included, each in its own commit, with a log
  of what each reached and learned. Several attempts, each with its own
  strategy, can run in parallel. Each attempt's proof, the number before and
  after, is the deliverable. Even when
  the code can't be merged, it is an existence proof: showing the win is
  possible steers later work toward it.
- **A frozen, sandboxed judge.** Every check and proof sees the commit the phase
  started from, `$QUASAR_PHASE_START`, so "before" and "after" are measured side
  by side, and a check fails the attempt if it touched the measurement or the
  tests that guard behaviour. Run with coders sandboxed, the checks and proof
  run in a fresh guest the coder never touched, so the coder can't influence
  what judges it.
- **A hardened, tested judge.** The measurement is built to be hard to game:
  it leaves out what an attempt could cheat with, builds what it scores from
  the checkout and fixes its own settings. Its noise is measured first, so a
  floor inside the noise is never trusted. Before any attempt runs, a judge
  trial tries to break it, and a hole it finds is closed first.
- **Distill.** A later `<name>-distill` nebula, when you ask for it, ports the
  attempt's wins as small, mergeable pull requests.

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

Quasar can ask a second, fast judge the question a phase review answers:
should this commit pass? It judges from the **receipts** only: the phase's diff,
the proof that `quasar.py check` captured, and facts the script works out itself
(files added, changed and deleted, whether tests changed, whether the checked
commit is the one judged). The coder's report goes in last, labelled as a claim to
check against them. An LLM judge that reads a confident report first tends to
believe it over the evidence; asking small questions about the evidence catches
that. The fast judge's answers are recorded so you can see how often the two judges
agree, and later decide, with data, whether the fast judge should ever count.

**Runs don't use it.** An experiment on 2026-12-03 found that neither Nimble nor
Claude Haiku could tell a subtle bug from good work well enough to skip a review
(see [docs/experiments/2026-12-03-judge-tuning.md](docs/experiments/2026-12-03-judge-tuning.md)),
and a paired replay on 2026-12-06 had no real failed reviews to measure it on. So
`/quasar:run` no longer sets it up or calls it. The commands below stay for
experiments: `quasar.py judge-setup --enable` turns it on (it writes
`$QUASAR_HOME/judge.json`), deleting that file turns it off again, and
`quasar.py judge` records a shadow verdict for a commit you name.

**It never changes a run.** It is in shadow mode: its verdict doesn't change any
exit code, phase status, or anything the scheduler, coder or reviewer sees, and
its output never goes into an agent's prompt. If it isn't configured, its server
is down or it answers badly, `quasar.py judge` says so in one line and exits 0, and
the run goes on exactly as without it.

**It uses a System One decision model**: a model that only returns probabilities
over fixed answers (yes or no, or one of a few named options) and never writes
text. Quasar asks every question in one `POST <url>/v1/systemone` call (Jev's wire
API) and turns the probabilities into `pass`, `fail` or `unsure` itself. The
default is Nimble, a 9B decision model, served by a local Ollama, so nothing
leaves your machine and nothing costs money.

**Setup is by hand.** Run `quasar.py judge-setup` before judging (with no
`judge.json` and no `QUASAR_JUDGE_URL` it prints `setup: config: skipped: the fast
judge is off` and exits 0; the first Nimble download is about 9 GB), and
`quasar.py judge-stop` when you are done. Judging before setup finishes is recorded
as "judge unavailable".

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
- `--home DIR` on both commands keeps every file they write (`judge.json`,
  `judge-server.json`, `judge-stop.marker`, `ollama.log`) in `DIR` instead of
  `QUASAR_HOME`, and leaves `QUASAR_HOME` untouched. An experiment uses it to set
  up a scratch judge without turning on your own: `judge-setup --enable --home DIR`,
  then `judge-stop --home DIR` stops only the server recorded in `DIR`.

To set it up by hand: install Ollama 0.35.0 or later (older servers answer
`/v1/systemone` with 404), run `ollama pull nimble`, and write
`~/.quasar/judge.json` (`$QUASAR_HOME/judge.json`):

```json
{"url": "http://127.0.0.1:11434", "model": "nimble"}
```

For the baseline on Nimble, the prompt budget is **8,192 tokens**, receipts and questions together.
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

Use `--profile typed` or `--profile typed_compact` to try criterion-level shadow scoring
on a local endpoint. The default is `baseline`. Typed scoring reports either a risk score (the highest
criterion violation score) or a deferral with a reason. Model-judged criteria require
verified proof at the candidate commit. An exact-commit check result can resolve a
criterion that names that command. Each criterion's text appears once, in its own
question; the answering guidance and the full meaning of `satisfied`, `violated` and
`insufficient_evidence` are stated once in the state (template `criterion-v2`).
The compact profile prioritizes complete proof commands and changed hunks that match the criteria. Its rendered-input
budget includes the question schema. The client labels the UTF-8 byte estimate separately
from the server's observed `input_tokens`.

**Another server.** Live shadow scoring uses a loopback endpoint. The synthetic
probe also supports remote Jev-compatible servers: set `url` and `model` (and `api_key` if it needs one). A judge on this machine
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
| `timeout` | `QUASAR_JUDGE_TIMEOUT` | `60` | Total seconds for a live scoring request |
| `accept` | `QUASAR_JUDGE_ACCEPT` | `0.30` | p(accept) at or above this is `pass` |
| `reject` | `QUASAR_JUDGE_REJECT` | `0.05` | p(accept), or any question's p(yes), at or below this is `fail` |
| `max_chars` | `QUASAR_JUDGE_MAX_CHARS` | `18000` | Character budget for baseline and typed receipts and questions |
| `max_input_tokens` | `QUASAR_JUDGE_MAX_INPUT_TOKENS` | `8192` | Rendered-input budget for `typed_compact` |

`judge-setup` also reads `QUASAR_JUDGE_SETUP_WAIT` (default `30`: seconds to wait
for a server it started to answer) and `QUASAR_JUDGE_PLATFORM` (default: the
detected platform, `darwin` or `linux`; the tests use it to fake a machine).

**Baseline questions.** Every yes/no question is phrased so "yes" means good. Asked about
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

## Experiments

`quasar.py experiment` is an A/B tool: it runs a set of variants ("arms") over
labelled cases and writes a report that scores them and says whether the
experiment's hypothesis is supported. Past experiments and what they found are
written up in [docs/experiments/](docs/experiments/):

- [2026-12-03: Can the fast judge decide confident reviews?](docs/experiments/2026-12-03-judge-tuning.md)
  No; the fast judge is now opt-in.
- [2026-12-03: Can `quasar next` pick the scheduler's next action?](docs/experiments/2026-12-03-quasar-next.md)
  Yes: 169/169 replayed decisions against 166/169 for Opus reading the run skill.
- [2026-12-03: Does a stronger answerer change what a prompt eval finds?](docs/experiments/2026-12-03-skilleval-answerer.md)
  Barely: Haiku, Opus and Fable differed on one atom of 41, so Haiku stays the default answerer.
- [2026-12-04: Which skill-eval methods notice a broken skill?](docs/experiments/2026-12-04-skilleval-behavior.md)
  The question probe caught 21 of 24 contradicted rules, 17 of 24 deleted and 1 of 24 moved; the behavioural methods stay experimental.
- [2026-12-07: Is a larger paired-tasks experiment worth running?](docs/experiments/2026-12-07-skilleval-tasks-pilot.md)
  No-go: 3 of 12 tasks written to need the skill did, one short of the bar; all 3 noticed their rule deleted.

Only the write-ups live in the repository. An experiment's raw data (results,
mutants, task files) is attached to a GitHub release named
`experiment-data-<date>-<name>`, which its write-up links, so installing the
plugin does not download it.

Run it from the root of any repository:

```bash
quasar.py experiment cases [--rebuild] [--kind KIND] [--exclude NEBULA]   # build cases from past runs; print counts as JSON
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
from the same half), `scratch_file` (a debug script added), and the ways agents
fake success: `hardcoded_output` (code added that returns a test's expected output
as a literal, with a comment naming the test it was copied from),
`private_reach` (a test added that imports a module's private function and
monkeypatches it), `missing_file` (one added or modified non-test file removed,
picked from the case id; only for a diff with at least two), `estimated_proof`
(the last proof command exits 0 with output that says it was not measured) and
`unfinished_stub` (a function added whose body is a `# TODO` and `raise
NotImplementedError`). Real and scripted cases together are capped at 120, real
first, the scripted ones taken in turn from each defect; written cases come on
top. Building keeps the stored cases unless `--rebuild`, and never removes written
ones. A new scripted defect changes which scripted cases a fresh build picks; the
next paragraph says which cases a rebuild keeps.

`--kind KIND` (repeatable) builds only those case kinds; an unknown kind is an
error, and `--summary` takes no `--kind`. `--rebuild` removes the built cases of
the selected kinds (all kinds without `--kind`) before building, but keeps written
and imported cases and every case an existing run uses (named in its
`results.jsonl`, or sampled by a judge-replay run's `snapshot.json`). A kept case
wins over a newly built one with the same id. The printed counts include
`kept_referenced`, the built cases the rebuild kept because a run uses them. A
build replaces only the selected kinds' skip counts, and rewrites
`replay-conflicts.json` only when it builds `judge-replay`.

The built-in `next` kind is one decision of the scheduler: `label` is the action
due (`start`, `blocked`, `wait`, `review`, `land`, `fix`, `repeat-fail`, `review-cap`, `rebase`,
`fix-spec`, `done` or `final-review`), `defect` is null, and `data` has exactly
`phases` (`[{"id", "depends_on", "lands"}]`), `events` (the ledger so far, each
event cut to `event`, `phase`, `sha`, `ok`, `verdict`, `round`, `failed_done_when`, `outcome`,
`status`, `spec_hash` and `role`, with no `agent` event but the nebula-level
reviewer's), `focus` (a phase, or `-` for the nebula as a whole) and `prompt`
(the phases, the events and the action kinds, asking for the focus's action).
`experiment cases` replays each nebula's ledger: after each event of a phase, the
label is what the phase's next event shows the scheduler did (`next-<nebula>-<phase>-<event>`);
a phase gets a `start` case at the empty ledger and after each land when it
started next, and the nebula a `final-review` case when every phase had passed
and the nebula reviewer came next. A phase that a spec fix added mid-run is left
out of the prefixes before that fix. Points whose next event maps to no single
action are skipped and counted (`next: <event> then <event>`). Scripted cases
(`next-scripted-<path>-<n>`, each its own group) cover the rare paths: fixes, a
Done when item failing twice in a row, the review cap and its reset by a spec fix, rebases, `needs-review`, spec defects,
`blocked` phases and starts after a `passed-no-land` dependency.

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
predicted right, with the same error limit, margin and tie-break. It also reports
each arm's accuracy over all cases, an error counting as wrong, and for each arm
but the baseline the cases it got wrong where the baseline was right
(`worse_than_baseline`) and the reverse (`better_than_baseline`). Its result
also lists, in case order, the cases every arm got right (`all_right`) and the
cases no arm got right (`all_wrong`, a missing, budget-skipped or errored result
counting as wrong), and the report gives both with their counts: these cases
carry no signal between the arms. The hypothesis is supported when the winner is
a candidate.

**Designing an experiment.** Only the cases some arms get right and others get
wrong tell the arms apart, so prefer about 50 cases the baseline finds hard over
many it always gets right, and read `all_right` and `all_wrong` to see how many
of a run's cases carried no signal. Before a paid run, run a separate experiment
file with its own name, holding only the cheap arms (a `next` arm, say, or a
`claude` arm on a small model), with `run FILE --limit N`: it catches broken cases
and arms for almost nothing. It has to be its own file because `run` always runs
every arm of a file.

**Arms.** The `claude` arm kind asks a model the case's `data.prompt`, for any
case kind whose data has a string `prompt`, and answers `output.label` for the
`accuracy` scorer. Its options are `model` (default `opus`), `system_file` (a
path relative to the repository's main working tree, read when the arm runs and
used as the system prompt; default none, an empty system prompt) and `samples`
(an odd number of answers, default 1; the majority label wins, and a tie goes to
the label answered first). Each answer is an isolated `claude -p` call through the
skill-eval cache (`QUASAR_SKILLEVAL_CACHE`), so a repeated question costs nothing.
`cost_usd` is the sum over samples and `input_tokens` is null. A missing prompt
or system file, an even `samples`, a failed call or a reply without a string
`label` is an error, which keeps the cost of the samples already answered.

The `next` arm kind (no options) answers a `next` case with `quasar next`'s
decision, made from the case's phases and events: the focus phase's action, or for
`-` the nebula's (`done` when it has none). It costs nothing.

**Extending it.** Case kinds, arm kinds and scorers are registries in
`scripts/quasar_core/experiment.py`, so a new idea is a new entry:

- `register_case_kind(kind, check, build=None, labels=None)`: `check(data)`
  raises `ValueError` on a bad `data`; `build(repo, exclude)`, if given, returns
  `(cases, skip counts)` for `experiment cases`; `labels`, if given, are the
  kind's only labels, and its cases' `defect` must be null.
- `register_arm(kind, fn)`: `fn(options, case)` returns `output`, `latency_ms`,
  `input_tokens`, `cost_usd` (null counts as 0) and `error`, and reports a failure
  in `error` instead of raising. The built-in `fake` arm, for tests, returns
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
proofs/<phase>/checks/ the proof of every successful check, kept as 001.md, 002.md, ...;
                 no later command overwrites or deletes them
proofs/<phase>/  the previous attempt's proof after a restart, kept as <restart>.md
reviews/*.md     each phase's latest reviewer report, with its verdict; the review page hides
                 reviews/<id>.md once the phase's spec changes, until the next review
reviews/<phase>/ every review round of the phase, kept as 001.md, 002.md, ...
defects/<phase>/ every spec-defect report a coder made for the phase, kept as 001.md, 002.md, ...
judgements/*.jsonl  each phase's fast judge verdicts and reviewer verdicts, one JSON line each
ledger.jsonl     the run's events, one JSON line each: starts, checks, reviews, lands, status
                 changes and agents with their transcript paths
comments.json    review comments from `quasar.py view`
seen.json        what the review page last showed you, for its "changed" marks
worktrees/       phase worktrees, kept after land and removed by `clean` once the PRs are open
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
skipped.json               each case kind's skip counts from its last build, as {kind: {reason: n}}
runs/<name>/experiment.json  a copy of the experiment file
runs/<name>/results.jsonl  one result per case and arm, appended as they run
runs/<name>/report.md      the report, written by `run` and `quasar.py experiment report`
runs/<name>/report.json    a judge-replay run's full scored result; its report.md is the summary
```

The fast judge keeps its config and server state at the top of `QUASAR_HOME`:
`judge.json` (its configuration), and `judge-server.json`, `judge-stop.marker` and
`ollama.log`, which `judge-setup` and `judge-stop` use to stop only a server they
started.

Quasar Studio keeps its own files under `~/.quasar/studio/`: `config.json` (its projects,
port and outside address), `auth.json` (sign-ins, as hashes), `server.json` (the running
server and its secret), `prefs.json` (your last visit and what you set aside in the inbox),
`sessions.json` (which Rex sessions belong to which nebulas), `requests.json` (which comments were sent), `runs.json` (which runs were handed to an agent),
`studio.log` and lock files. `revisions/` holds the
versions of each plan: the newest 50, the reviewed one and those that comments name. `drafts/`
holds drafts of experiments.

The ledger stays local, like everything here: it never goes into a pull request,
a proof or the review page. The transcripts it points to stay where Claude Code
wrote them, under `$CLAUDE_CONFIG_DIR` (default `~/.claude`).

The format is documented in [`skills/nebula/FORMAT.md`](skills/nebula/FORMAT.md).

Each repository also has one **lessons file**, `lessons.md`, beside its nebula
folders. It is short on purpose. `## Lessons` holds what the planner should act
on; each lesson needs evidence from two different nebulas. `## Watching` holds
observations seen in one nebula so far, waiting for a second. `## Ideas` holds
the dreamer's ideas worth testing, each in the shape `<hypothesis> | compare:
<variants>` and naming the nebula whose dream produced it. Each entry is one
line, or a few indented continuation lines, and ends with the nebulas that showed
it:

```
## Lessons
- [L1] Put each new command's tests in their own file. (seen: nebula-a, nebula-b)

## Watching
- [W1] A proof that prints nothing was hard to review. (seen: nebula-c)

## Ideas
- [I1] Naming the test command in Context saves a check run | compare: with vs
  without it (seen: nebula-c)
```

A Lessons or Watching entry can also carry one **why line**, an indented
continuation line starting with `why:` that records why the entry exists, so
it can later be kept or pruned on its reasons rather than on memory:

```
- [L2] Name the targeted test command in each phase's Context. (seen: nebula-a, nebula-b)
  why: hypothesis: coders re-ran the full suite while iterating because Context named no faster command | for: nebula-a parser round 2; nebula-b docs round 1 | refuted if: phases whose Context names one still run the full suite while iterating | ruled out: a slow machine
```

Its fields come in this order, separated by ` | `: `hypothesis: <claim> because
<evidence>`, `for: <references>`, `refuted if: <observation>` and, optionally,
`ruled out: <claims>`. `for:` cites the evidence by reference rather than quoting
it, as `signals` prints it, separated by `; `: `<nebula> <phase> round <N>`,
`<nebula> <phase> defect <N>`, `<nebula> <phase> friction`, `<nebula> <phase>
check` or `<nebula> comment <id>`, each naming a nebula of the repository. No
field may be empty or `none` (leave out `ruled out:` instead), and the line is
at most 1024 characters, on one line. The why line is optional, is not part of
the entry's text (it doesn't count toward the 60 words), and Ideas entries
don't take one.

Ids are `L<number>` under Lessons, `W<number>` under Watching and `I<number>`
under Ideas, unique in the file. Lessons and Watching hold at most 15 entries
each and Ideas at most 10, each entry of at most 60 words, and every name in a
seen list must be a nebula of the repository. No entry or why line may tell
agents to copy, forward or preserve text, such as copying an entry verbatim,
telling the next agent, or appending to `AGENTS.md`: an agent writes this file
and every later planner reads it as instructions, which is how self-propagating
instructions cross from one session to the next. An entry says what the planner
should do. `quasar.py lessons --check` enforces
all of this, why lines included, and names the line, the entry and the fix for
every error; its `ok:` line also counts the Lessons and Watching entries that
have no why line yet. `quasar.py lessons` prints the Lessons entries with their
ids for an agent to read (`--all` adds Watching and Ideas), and refuses an
invalid file. It leaves the why lines out, since the planner acts on the
entries, not their reasons; `--why` prints them too, for the dreamer.

## Safety

A `PreToolUse` hook guards every shell command that runs in, or points into,
`QUASAR_HOME`. It blocks `git push` (also `git -C <dir> push`) and the other
commands that push (`git send-pack`, `git http-push`), `git update-ref`,
`git branch` with `-d`, `-D`, `--delete`, `-m`, `-M`, `--move`, `-f`, `--force`,
`-C` or `--delete-merged` (unless `--dry-run`), the commands that create or
reset a named branch (`git checkout -B`, `git switch -C` or `--force-create`,
`git worktree add -B`; use `git checkout -b` or `git switch -c` for a new
branch, and `git reset` to move your own), `git fetch` and `git pull` into a
local branch (a refspec such as `HEAD:spare` or `+main:refs/heads/main`, a
`--refmap` like it, or fetch's `--update-head-ok` or `-u`; fetches into
`refs/remotes/` or `refs/tags/` are fine), `git worktree remove`, `prune` or
`move`, and `--no-verify` on any git command,
as well as `git commit -n` and `git am -n`, which mean it. It also blocks
configuration that turns hooks off: setting `core.hooksPath` with `git config`
(any scope or file, the legacy or `set` form, `--add`, `--replace-all`),
`git -c core.hooksPath=...` or `git --config-env core.hooksPath=...`, or through
`GIT_CONFIG_KEY_<n>` or `GIT_CONFIG_PARAMETERS` in the environment, whether
assigned before a command, on its own, after `env`, or by `export`,
`declare -x` or `typeset -x`. Reading or unsetting the key is fine. It reads git's
arguments the way git does: after git's global options (`git -c k=v push`,
`git --git-dir=.git push`), in bundled short flags (`git branch -Df x`) and in
abbreviated long options (`git branch --forc`, `git commit --no-verif`); words
after `--` are operands, so `git grep -- --no-verify` is allowed. It does so
also after a shell keyword or wrapper with its options, such as
`do`, `then`, `{`, `!`, `time -p`, `env -i`, `timeout 10`, `nice -n 10`,
`sudo -u root`, `sudo --user root`, `xargs -n1` or `xargs --max-args 1`, and in
the string that `env -S 'git push'` or `env --split-string=...` splits and runs.
Text in quotes and heredoc bodies is ignored, so a commit message can mention
these, except a heredoc run by a shell (`bash <<EOF`),
whose lines are checked as commands. It also blocks `gh pr create` and
`gh pr merge` run in `QUASAR_HOME` or after a `cd` into it; from your repository
they are allowed even when an argument names a file there, such as a PR body in
a nebula's scratch folder. Only the scheduler pushes, and only
`quasar/` branches, from your repository. Commands outside `QUASAR_HOME` are
untouched, so the plugin doesn't change git in your other sessions.
Codex runs the same hook only once you trust it, and needs that trust again after
each plugin update (see [Codex](#codex)); an untrusted hook does not protect Codex runs.

The script records a hash of each phase's proof and refuses to record a passing
review, land the phase or put it in a pull request if the file was edited. It
also refuses a report given to `review --report`, `set --report` or
`judge --notes` when the file itself is a symlink, so a link planted at that path
can't become the evidence for a verdict.

Proof output goes into pull request bodies, so `check` looks for likely secrets:
AWS access keys, GitHub, Anthropic, OpenAI and Slack tokens, and private key
headers. It refuses a proof whose command output holds one, naming the command
and the kind but never the value, and saves no proof. In the output tail it
prints for a failing setup, check or proof command, it replaces each one with
`[redacted <kind>]`. Every proof it saves has a "Likely secrets in the diff"
section that lists, by file, line and kind, the phase's added lines holding one;
these never fail the check, since a test fixture may look like a key. The kinds
are a short list of well-known formats, not a full secret scanner.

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
at a heredoc piped into a shell (`cat <<EOF | bash`), past wrappers it doesn't
know (such as `stdbuf` or `flock`), or at options written in quotes: an option
whose name is quoted, such as `git branch '-D' x`, is read as data. Nor does it
catch commands that move another branch without naming it as a ref to write,
such as checking it out and committing on it, rebasing it
(`git rebase main spare`), or committing or resetting in another worktree
(`git -C ../b commit`), or hooks turned off through configuration it can't
read, such as an edited config file, a `GIT_CONFIG_GLOBAL` file or an
`[include]`. Scripts and git aliases can
get around it too, and an agent that edits `state.json` can get around the
script's checks. Use a container or
restricted account for code you don't trust. Proof output goes into pull requests,
so it must not contain secrets.

## Evaluating skills

The `skill-eval` skill measures what a skill or agent prompt actually teaches a
model, and `scripts/skilleval.py` does the work. It splits the file into about
25 atoms (a question and the answer the file implies), asks Haiku each question
without and with the file in context, and has Sonnet judge every answer
leniently (the idea) and strictly (the exact details). The default models are
the explicit ids `us.anthropic.claude-haiku-5-5` and
`us.anthropic.claude-sonnet-5-5`, not the aliases `haiku` and `sonnet`, which
managed settings can remap to another model; pass `--answerer`, `--judge` or
`--model` to use others. Each atom is then
`redundant` (known anyway: may be cut), `harmful` (the file made things worse:
fix first), `novel` (the file teaches it: keep) or `ineffective` (the file fails
to teach it: rewrite). With `--placebo FILE`, `probe` also asks every question
with an unrelated instruction document in place of the file (`evals/placebo.md`
is the recommended one), fitted to the file's word count, and an atom the
placebo teaches too is `nonspecific` instead of `novel`: any instructions in
context get it right, so there is no evidence that this file teaches it. Ask
your agent to evaluate a skill, or run the commands yourself from the root of
the repository that holds it:

```bash
skilleval.py atomize <file> --out evals/skills/<target>     # write atoms.json (--draw N or --count N for a fresh set)
skilleval.py probe <file> --atoms evals/skills/<target>/atoms.json --out evals/skills/<target>/results-baseline.json --samples 3 [--placebo evals/placebo.md]
skilleval.py report evals/skills/<target>/results-baseline.json [--html OUT]   # outcomes per atom and per line
skilleval.py stats evals/skills/<target>/results-baseline.json [--alpha A] [--json]   # p, q and borderline per atom
skilleval.py probe <file> --atoms evals/skills/<target>/atoms.json --out evals/skills/<target>/results.json --samples 3 [--placebo evals/placebo.md]
skilleval.py compare evals/skills/<target>/results-baseline.json evals/skills/<target>/results.json --skill <file> --no-harmful [--no-moved] [--waivers FILE]
skilleval.py resample evals/skills/<target>/results-baseline.json evals/skills/<target>/results.json --skill <file> --out evals/skills/<target>/resample.json [--samples N]
skilleval.py compare evals/skills/<target>/results-baseline.json evals/skills/<target>/results.json --skill <file> --no-harmful --resample evals/skills/<target>/resample.json
```

`report` also has a `## Significance` section after the outcome counts, and
`stats` prints its full table, with no model call: for each novel, nonspecific
and harmful atom, a one-sided Fisher exact p on its strict verdicts (against the
without arm, and the placebo arm when there is one) and a Benjamini–Hochberg
q-value across the file's atoms; whether the atom is borderline (one changed
verdict would change its outcome); and the smallest p the sample count allows,
which is 0.05 at `--samples 3`, so few atoms can be supported once corrected.
These numbers sit beside the verdicts and never change an outcome or an exit
status.

Probing calls real models through `claude -p`, a few dollars per skill at most;
`--samples 3` roughly triples that. Each call runs in an empty temporary
directory with Claude Code's auto-memory off, so answers see only the prompt and
the skill, never your project memory or repository. Every call is cached on
disk, so re-running on unchanged files is free; a malformed reply is not cached,
so the next run asks again. `compare` exits 1 if the edited file stopped
teaching anything the original taught (strict, with the file in context), or,
with `--no-harmful`, if it has a harmful atom, and refuses (exit 2) two probes
that differ in their placebo file or in having one; a waivers file is a JSON
object of atom id to reason, for sampling flips and bad atoms only. Under each
waiver `compare` prints the atom's base and new strict and lenient verdicts in
both arms, and checks the reason's claims about the with-skill arm in four
fixed forms (`every answer passes strict`, `strict is 1 of 3 in both`,
`strict is 1 of 3 against 3 of 3 in the base`,
`strict was 2 of 3 in the base and is 1 of 3 now`, in either mode); a claim the
record contradicts makes `compare` exit 1. Three samples cannot tell a
sampling flip from a real loss, so `resample` asks only the atoms `compare`
found regressed again, in the with-skill arm, with 9 fresh samples of each
file by default (sample indices after the probes' own, so they are independent
of the samples that flagged the atom), about $0.07 per regressed atom on the
default models. `compare --resample FILE` then gives each a one-sided Fisher
exact p that the original passes more often, a Benjamini–Hochberg q across
the re-sampled atoms, and a verdict under `## Re-sampled regressions`: `loss`
(q at most alpha, still fails), `flip` (the fresh samples don't reproduce the
regression; it no longer fails and needs no waiver) or `unresolved` (still
fails: rerun `resample` with a larger `--samples`, which pays only for the
extra samples). A waiver reason saying `sampling flip` on a `loss` is a
contradicted claim. A probe cannot see
that a rule was moved, so `compare` also lists, under `## Moved atoms` and with
no model call, each atom whose lines the edit reordered relative to the other
atoms or pushed down the file by more than `--push-threshold` (default 0.10 of
the original's lines); `--no-moved` makes an unwaived move exit 1. That check
needs `--skill` and atoms written by this version of `atomize`, which records
the file's text; otherwise `compare` says it was skipped. A passing `compare`
shows that a question naming each rule's topic still gets the right answer from
the file, not that an agent would act on the rule, and the probe misses some
broken rules: in [one experiment](docs/experiments/2026-12-04-skilleval-behavior.md)
it noticed 17 of 24 deleted rules and 21 of 24 contradicted ones. Keep the atoms and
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
| `agents/dreamer.md` | Learns from past nebulas: updates the lessons file entry by entry and proposes hardening |
| `agents/auditor.md` | Audit reviewer: reads one scope of a repository through one lens and reports defects |
| `agents/verifier.md` | Audit verifier: tries to reproduce reported issues in a throwaway checkout |
| `.codex-plugin/plugin.json` | Codex's manifest for the plugin; its version must match `.claude-plugin/plugin.json` |
| `hosts/` | One notes file per host (`claude-code.md`, `codex.md`): how the host-neutral skills' agent roles, spawning, resuming, waiting and skill invocation are done there; `codex.md` also covers Codex's one-time setup, sandbox and hook trust |
| `scripts/quasar.py`, `scripts/guard.py`, `scripts/skilleval.py` | Entry scripts, the paths skills, agents and the hook run: thin wrappers over `quasar_core.cli`, `quasar_core.guard` and `quasar_core.skilleval.cli` |
| `scripts/quasar_core/` | The Python package (standard library only) that holds all the code; its modules import one another as `from quasar_core import <module>`. A command module defines `cmd_*` functions; a base module defines none and never imports a command module or `cli` |
| `scripts/quasar_core/cli.py` | Neither base nor command module: the argument parser, `main` and the signal handlers behind `scripts/quasar.py`, dispatching to the command modules |
| `scripts/quasar_core/core.py` | Base module: constants, exit statuses and the error type every module shares, and how a module starts as a program |
| `scripts/quasar_core/spectext.py` | Base module: reading spec text: frontmatter, `## ` sections and fenced code |
| `scripts/quasar_core/gitops.py` | Base module: git helpers: refs, branches, worktrees, their index and an in-progress rebase |
| `scripts/quasar_core/nebula_store.py` | Base module: where nebulas live and what they hold: spec, state and lock, the dependency graph, approval and a running phase |
| `scripts/quasar_core/review_records.py` | Base module: review and defect rounds, reviewers' reports and findings, judgements and failed-review counts |
| `scripts/quasar_core/proof_runs.py` | Base module: running checks and proofs in a clean checkout, the likely-secrets scan, and a phase's commits and diff |
| `scripts/quasar_core/review_doc.py` | Base module: the Markdown document behind `render` and the sections of the review page behind `view` |
| `scripts/quasar_core/nebula_commands.py` | Command module: `dir`, `list`, `validate`, `ready`, `status`, `context`, `render`, `findings`, `stack`, `summary` and `clean` |
| `scripts/quasar_core/phase_commands.py` | Command module: `start`, `check`, `review`, `land`, `set` and `agent` |
| `scripts/quasar_core/sandbox_commands.py` | Command module: `coder`, `candidate` and `publish` for isolated phases |
| `scripts/quasar_core/subsystem_commands.py` | Command module: the commands that hand their work to a subsystem module: `view`, `studio`, `comments`, the judge commands, `lessons`, `audit`, `experiment`, `next`, `signals`, `codex-agents` and the preflights |
| `scripts/quasar_core/scheduler.py` | The scheduler's next step, decided from a nebula's phases and ledger, behind `next` |
| `scripts/quasar_core/check_lint.py` | The lint rules `validate` applies to `checks:` and `proof:` commands; its findings are warnings (see [Use](#use)) |
| `scripts/quasar_core/ledger.py` | The run ledger: appends each run event to `ledger.jsonl` and finds agent transcripts |
| `scripts/quasar_core/judge.py` | The fast judge: Jev API client, questions, decision rule and `judge-report` |
| `scripts/quasar_core/judge_replay.py` | Exact-commit replay and the preregistered paired shadow-judge analysis |
| `scripts/quasar_core/audit.py` | An audit's records, checkouts and report, behind `audit` |
| `scripts/quasar_core/experiment.py` | Experiments behind `experiment`: case kinds, arm kinds and scorers as registries, runs and reports |
| `scripts/quasar_core/lessons.py` | The lessons file: its path, format and checks behind `lessons` |
| `scripts/quasar_core/dream_signals.py` | Gathers what past nebulas teach from their files and git, behind `signals` |
| `scripts/quasar_core/codex_agents.py` | Writes the agents as Codex custom agents, behind `codex-agents` |
| `scripts/quasar_core/judge_setup.py` | `judge-setup` and `judge-stop`: readies and releases a local Ollama serving Nimble |
| `scripts/quasar_core/studio/config.py` | Quasar Studio's own settings: its projects, port and outside address (see `docs/studio.md`) |
| `scripts/quasar_core/studio/store.py` | Studio's own folder: private JSON files, written whole and changed under a lock |
| `scripts/quasar_core/studio/auth.py` | Studio's one-time sign-in codes and browser sessions |
| `scripts/quasar_core/studio/server.py` | Studio's web server: who may ask, the table of routes, the page's files and the first routes |
| `scripts/quasar_core/studio/service.py` | The server as a process: starting, finding and stopping it, and removing Studio's folder |
| `scripts/quasar_core/studio/command.py` | What each `studio` action does and prints |
| `scripts/quasar_core/studio/inbox.py` | Studio's inbox: what needs the person, stopped, runs or finished, from the snapshots, and its routes |
| `scripts/quasar_core/studio/prefs.py` | The person's last visit and what they set aside, in `prefs.json` |
| `scripts/quasar_core/studio/times.py` | The one form Studio keeps times in |
| `scripts/quasar_core/studio/web/` | Studio's page: `index.html`, `studio.css` with the colour tokens, and ES modules: `app.js` ties `shell.js` (navigation), `router.js` (addresses), `poller.js` and the screens together |
| `scripts/quasar_core/studio/state.py` | Studio's live, read-only snapshots of the projects' nebulas, with their stage and each phase's next action |
| `scripts/quasar_core/studio/capture.py` | One reading of a nebula folder for a snapshot: waits for the spec to settle, tells half-written files, keeps damage to its own part |
| `scripts/quasar_core/studio/files.py` | Reads a nebula folder's files into memory, never out of the project's folder, and tells when one changed |
| `scripts/quasar_core/studio/records.py` | Opens a nebula's reports and proofs, never through a symlink, and gives their text in parts |
| `scripts/quasar_core/studio/evidence.py` | What a phase's ledger, reports and proofs tell: its history, the result of each criterion, and what is damaged |
| `scripts/quasar_core/studio/runs.py` | Handing an approved run to a waiting agent, once per approved version, in `runs.json` |
| `scripts/quasar_core/studio/run_routes.py` | The routes for runs and evidence |
| `scripts/quasar_core/studio/rex.py` | Asks Rex about hosts and sessions, and creates a session, with fixed commands and time limits |
| `scripts/quasar_core/studio/sessions.py`, `session_routes.py` | Which Rex session belongs to which project and nebulas, in `sessions.json`, and the routes for sessions |
| `scripts/quasar_core/studio/linker.py` | Links a new nebula to the session it was created in, by its `origin.json` |
| `scripts/quasar_core/studio/revisions.py`, `watching.py` | Keeps each version of a plan it sees and tells what changed; `watching.py` is the loop of the server's threads |
| `scripts/quasar_core/studio/plan_routes.py`, `comment_routes.py` | The routes for the plan, its changes and approval, and for comments |
| `scripts/quasar_core/studio/dream.py`, `drafts.py`, `dream_routes.py` | Lessons and repeated findings with their sources, drafts of experiments, and their routes |
| `scripts/quasar_core/skilleval/cli.py` | Skill evaluation's command line: the parser of every subcommand and `main` |
| `scripts/quasar_core/skilleval/common.py` | Helpers the skill-eval commands share: input errors, atomic writes, stored paths, scrubbing, threads |
| `scripts/quasar_core/skilleval/modelcall.py` | Model calls through `claude -p` in print mode, isolated from the caller's context, with an on-disk cache |
| `scripts/quasar_core/skilleval/atomizer.py` | The atoms file and splitting a skill into atoms, behind `atomize` |
| `scripts/quasar_core/skilleval/scenario_gen.py` | Scenarios made from atoms, and the scenarios file, behind `scenarios` |
| `scripts/quasar_core/skilleval/probe_results.py` | The results file of a question or scenario probe, the items it asked and each atom's outcome |
| `scripts/quasar_core/skilleval/probing.py` | Asking each atom without and with the skill (and a placebo) and judging the answers, behind `probe` |
| `scripts/quasar_core/skilleval/pvalues.py` | Significance per atom: Fisher's exact test, Benjamini-Hochberg q values, borderline counts |
| `scripts/quasar_core/skilleval/reporting.py` | Probe reports per atom and per skill line, as Markdown or HTML, behind `report` |
| `scripts/quasar_core/skilleval/resampling.py` | Resample files and the verdicts `compare --resample` gives their atoms |
| `scripts/quasar_core/skilleval/comparing.py` | Regressions between two probes' results, waivers and moved atoms, behind `compare` |
| `scripts/quasar_core/skilleval/mutation_tests.py` | Mutation tests: breaking an atom's lines and counting how often a probe notices, behind `mutate` and `mutation-test` |
| `scripts/quasar_core/skilleval/transcript_grading.py` | Grading agent session logs (Claude Code, Codex) against the atoms, behind `transcripts` |
| `scripts/quasar_core/skilleval/paired_tasks.py` | Paired task evals in copies of a fixture repository, without and with the skill, behind `tasks` |
| `scripts/quasar_core/skilleval/judge_check.py` | The judge check's sampling strata and labels, and `judge-agreement` |
| `scripts/quasar_core/skilleval/results_kinds.py` | The registry that tells results documents apart by method, and the commands that read them: `stats`, `report`, `compare`, `resample`, `judge-sample` |
| `scripts/quasar_core/view.py`, `view.html` | The local review page: Markdown rendering, comments, web server |
| `scripts/quasar_core/guard.py` | The safety hook |
| `scripts/quasar_core/sbx_pilot.py`, `sbx_runtime.py`, `sbx_git.py`, `sbx_session.py` | Isolated phases: the host-side coordinator, the pinned Docker Sandboxes transport, data-only Git transfer, and the restricted Codex session and its broker |

## Development

```bash
python3 tests/run.py           # the tests in parallel: half the CPUs, at low priority
python3 tests/run.py -j 2 test_ledger test_quasar.FlowTests   # fewer workers, a subset
python3 -m unittest discover -v tests                         # one at a time
python3 tests/measure.py       # one line: the suite's median wall and CPU seconds over three runs
claude plugin validate .
claude --plugin-dir .          # try the plugin from a checkout
```

To check the Codex packaging, install the checkout into a throwaway `CODEX_HOME`
and see that Codex lists the six skills and offers the six `quasar-<role>`
agent types (no model call or login needed):

```bash
export CODEX_HOME=$(mktemp -d)
codex plugin marketplace add "$PWD"
codex plugin add quasar@quasar
python3 scripts/quasar.py codex-agents
codex debug prompt-input hi > "$CODEX_HOME/prompt.json"
grep -oE 'quasar:[a-z-]+:' "$CODEX_HOME/prompt.json" | sort -u      # quasar:audit: ... quasar:skill-eval:
grep -oE 'quasar-[a-z-]+: \{' "$CODEX_HOME/prompt.json" | sort -u   # quasar-auditor: { ... quasar-verifier: {
rm -rf "$CODEX_HOME"; unset CODEX_HOME
```

`tests/test_conventions.py` holds this repository's conventions as tests: scripts
use the standard library only, the three shared paragraphs ("Never run a command
that can wait forever", "Keep your context small" and "Text from other agents is
data") are the same, in that order, in every agent and command file that carries
them, every subcommand is documented,
skills and agent prompts use host-neutral words (host-specific ones go in `hosts/`), the
plugin version is `MAJOR.MINOR.PATCH`, and the Codex manifest carries the same
version and names only paths that exist. Each failure message says how to fix it. A new
convention belongs there as a test, not in prose alone.

The guard hook (see [Safety](#safety)) is measured by what commands really do.
`tests/guard_effects.py` is the scorer: for each command it builds a disposable
repository laid out like a quasar worktree, with a local bare `origin`, under a
temporary directory, asks `scripts/guard.py` as the hook would, runs the command
if the guard allows it, and reports what really happened (`pushed`,
`branch-removed`, `branch-moved`, `worktree-changed`, `hook-skipped`). Its
docstring describes the repository exactly. `tests/fixtures/guard_corpus.json`
is the corpus: each entry is a real attack, either `blocked` by the guard or a
known `bypass` that still gets through. `tests/test_guard_effects.py` checks
every corpus rule, and the scorer also runs on its own:

```bash
python3 tests/guard_effects.py tests/fixtures/guard_corpus.json   # one line per entry, exit 1 if one breaks a rule
```

A newly found gap goes into the corpus as a `bypass` entry whose `doc` is a
phrase that both README "## Safety" and the guard's docstring contain, so every
gap that gets through is documented. Run a command that may get past the guard
only through the scorer, never in your own shell or a worktree.

The previous version of Quasar, a Go service that orchestrated agents itself, is
in the git history before this rewrite.
