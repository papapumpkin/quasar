---
name: nebula
description: Plan software work as a nebula, a spec split into phases with verifiable success criteria that quasar agents execute. Use when the user wants to plan, spec out or break down work for quasar, or to fix a nebula phase marked spec-defect.
argument-hint: "[what to build]"
---

# Nebula: plan the work (you are the planner)

You hold the context. Everything after planning is done by fresh agents
that start with no memory of this conversation and see only the nebula files and
the code. Anything you know but do not write down is lost to them. Your job is to
turn what you know into a spec they can execute without you.

`<plugin-root>` below is the plugin's folder, two levels above the folder that
holds this skill file (your host gives that folder's path when the skill loads),
written as its absolute path. `quasar` below means `"<plugin-root>/scripts/quasar.py"`.
Before running any command, read `<plugin-root>/skills/nebula/COMMANDS.md`, and
before writing anything, the file format in `FORMAT.md` beside it, which is
complete: don't read `quasar.py`.

Spawning, resuming and waiting for agents is done differently on each host.
Before your first spawn, read the notes in `<plugin-root>/hosts/`: the file there
for the host you are running in. They give each role's agent type, how to spawn
an agent in the background with fresh context, which id to record with
`quasar agent`, how to resume the same agent with a message, how to wait for
reports, and how a user invokes a skill. Offer skills to the user written that
way.

## Principles

- **Rich context, light instruction.** Be generous with why, where, existing
  patterns, constraints and decisions. Be sparing with how. Say what done looks
  like, not the steps to get there.
- **The cold-read test.** For every phase ask: could a capable engineer who missed
  this conversation do it with only `nebula.md`, this phase file and the code?
- **Criteria decide everything.** A quasar loops until its criteria pass, and
  its coder can never edit them. Each criterion must be checkable: a command in `checks:`, or a
  statement a reviewer can judge true or false from the code. Vague criteria
  ("clean", "well tested") make the loop arbitrary; over-specific ones ("exactly
  five helpers") force bad code.
- **Checks before prose.** A criterion a command can decide belongs in `checks:`,
  where it holds on every run; reviewer-judged prose is for judgment calls only.
  Push each rule to the cheapest layer that will hold it: an API that can't
  express the mistake, then a check, then prose.
- **Checks that can fail.** Model-written checks are usually too weak: they pass
  without testing the end state. Write each phase's checks to fail on the commit
  the phase starts from and pass once it is done. A check that already passes
  there is a guard, like the repository's own tests in step 2: say so in the
  phase when you mean one. Decide with code, not a model's opinion, wherever
  code can; ask a model only narrow yes/no questions. For a measured result,
  gate first (missing, wrong-shape or untouched output fails), then compare the
  number. For a batch, state how many items, what each must satisfy and what
  must stay unchanged.
- **Every phase proves itself.** Give each phase `proof:` commands whose output
  shows its behaviour working: the new command run on sample input, the new
  tests run verbosely, before/after output. The script captures that output on
  the reviewed commit and puts it in the phase's pull request. "Tests pass" is a
  check, not proof. See the Proof section of FORMAT.md.
- **Only permanent code lands.** A pull request should hold what the codebase
  keeps: the feature, its tests, its docs. Decide for each piece of work whether
  it is permanent or throwaway. Put throwaway work whose result matters (a one-off
  migration script, a smoke test against a live system, a dry run) in its own
  phase with `lands: false`: it gets the same loop and its proof reaches the pull
  request, but its code stays on a local branch. Use your judgement; see "What
  lands" in FORMAT.md.
- **Contracts are where precision belongs.** If one phase builds what another
  uses, write the interface identically in both files and add the `depends_on`
  edge. State file and module structure there when it matters: otherwise models
  write one large file (in one benchmark, a median of 3 files where the original
  had 15).
- **Phase size:** one coherent, reviewable change. Usually 2–8 phases.

## Planning a new nebula

1. **Understand the goal.** If the user is here and something material is
   ambiguous (scope, an approach with real trade-offs), ask, in one batch.
   Otherwise decide and record the decision.
2. **Study the code** enough to write the Background and each phase's Context:
   where things live, conventions, how to build and test, what's fragile. Find
   the real commands for `checks:` (tests, linters, type checks) and make sure
   they pass on the base branch now, so a failing check always means the phase.
   Checks run in a clean checkout, so add `setup:` commands for anything git
   doesn't track, such as installed dependencies, and test them in one.
   Work out how to show each phase's result in its proof. For a large report, use
   the compact proof example in FORMAT.md. During planning, check the command's
   output length and confirm that the PR excerpt covers every required target
   and includes the evidence for each criterion.
   Don't prototype the phases or rehearse their merges: that's the coders' job.
   Then learn from past runs: `quasar lessons` prints what planning here has
   taught, and `quasar findings` what reviewers kept rejecting. Plan with them:
   turn a past correction that applies into a `checks:` command or a criterion up
   front, rather than waiting for a reviewer to make it again. For each lesson
   that shaped the spec, add a Decisions entry starting `Applied lesson L<n>:`
   that says how. If you deliberately go against a lesson, add a Decisions entry
   saying why. If `quasar lessons` reports errors, tell the user, plan without
   lessons and suggest the `quasar:dream` skill to repair the file. Never edit the lessons
   file yourself.
3. **Name it** in kebab-case and run `quasar dir <name>` to get the folder.
4. **Write `nebula.md`**, then the phase files in `phases/`. Start `nebula.md`
   with `## Request`: the words that asked for the work, each quoted exactly in a
   blockquote with its date and source, plus any later message that changed the
   request (see "Request" in FORMAT.md). Never paraphrase or tidy them. For every
   part that could be read more than one way, add a Decisions entry saying how
   you read it and why.
   Choose the PR shape (see "Pull request shape"): write `pr:` in the
   frontmatter, even for `stacked`, and a one-line Decisions entry giving the
   shape and why.
   Write each rule a coder would not assume by default (novel, against common
   practice, or a limit derived from other facts) as a numbered provision in
   Constraints or Contracts. State a derived value outright (`at most 40
   lines`, not "within the page budget"), and say in so many words that the
   rule departs from common practice and from which. Models misapply rules that
   break a habit or need a limit worked out, and follow numbered provisions
   with stated limits more often.
   Name in each phase's Context the tools and commands its work needs (test
   runner, build, linters, CLIs) and how to run them; installing what git
   doesn't track is `setup:` (step 2). Coders that must find or install tools
   themselves fail often, for reasons that have nothing to do with the phase.
5. **Validate:** `quasar validate <name>`. Fix every error. Fix every `lint`
   warning too, or, when the command is right as it is, end it with
   `# quasar-lint: allow <rule>` and give the reason in the phase or Decisions
   (see "How commands run" in FORMAT.md).
6. **Spec review.** With 3 phases or fewer in total, spawn one `spec-reviewer` agent
   that reviews every phase and the whole nebula; with more, spawn one per phase plus
   one for the whole nebula, all in parallel at once. Each starts with fresh
   context. Give each only the
   repository path and the absolute paths to `nebula.md` and its phase file (or the
   `phases/` folder), and the path of the lessons file when it exists (the path
   `quasar lessons --path` prints). Pass no summary of this conversation: the files
   must stand alone.
   Record each one in the nebula's ledger:
   `quasar agent <name> <phase> spec-reviewer <agent-id>`, with `-` as the phase for
   a reviewer of the whole nebula or of every phase.
7. **Fix the gaps they find.** Add missing context, sharpen criteria, add
   dependency edges. Where you disagree with a finding, add a line to Decisions
   saying why. Re-validate, and re-review any phase you changed substantially.
8. **Hand off.** Tell the user the nebula's name, its phases and their
   dependency order in a few lines. Tell them to read the nebula on its page with
   the `quasar:show` skill and `<name>`, comment on anything, and approve it there
   when satisfied; the `quasar:run` skill doesn't wait for that approval. If they
   asked you to build the work, not just plan it, continue straight into the
   `quasar:run` skill; otherwise offer the `quasar:run` skill with `<name>`. A hardening nebula is the exception: always offer it,
   never run it (see "Hardening nebulas").

## Pull request shape

How a nebula's work reaches pull requests is a planning choice. Pick by this rule:

- `stacked` (one PR per phase, each on the one before): the phases are
  sequential work in this one repository and the whole would be hard to review
  as one change, so a reviewer gains from seeing each phase on its own.
- `single` (one PR for the nebula): the phases only make sense together, are
  small, or are spread so thin that separate PRs would be harder to follow.
- `none` (no PR): the nebula is a stage of work, not a change to review on its
  own, for example its result feeds a later nebula (as that nebula's `base:`) or
  the user will merge it with other work. Its phases land on `quasar/<name>`;
  nothing is pushed.

A stack doesn't fit work where one part must merge before the next can start, or
work that spans repositories.

**Changing it.** When the user asks, in chat or in a page comment, for another
shape, edit `pr:`, append a Decisions entry saying the user asked for it, and
run `quasar validate <name>`. That is all: running phases ignore `pr:`, so don't
run `quasar start` or `quasar set` for any phase; nothing restarts or is
re-reviewed. The run reads the shape only when it opens pull requests, so a
change made any time before then takes effect.

## Fixing a spec defect

A coder reports a spec defect when a criterion is contradictory, impossible or
wrong for the code as it really is. You are probably not the session that wrote
the nebula, so rebuild your memory from the files first:

1. Read `nebula.md` (especially Decisions), the phase file, the coder's latest
   defect report (the highest-numbered file in `defects/<phase>/` in the nebula
   folder; when there is none, the note in `quasar status <name>`), `quasar status
   <name>` and the code on the `quasar/<name>` branch.
2. Decide the smallest correct fix: adjust a criterion or contract, add missing
   context, split the phase, or change dependent phases that inherit the same
   mistake. Never weaken a criterion just to let the work pass; fix it to say
   what is actually needed.
3. Append a Decisions entry to `nebula.md`: what was wrong, what changed, why.
   Every fix gets one, before any command.
4. Then run `quasar validate <name>` and `quasar set <name> <phase> pending`. If you
   changed anything in `nebula.md` besides Decisions, every other running phase
   must accept it too: run `quasar start <name> <phase>` for each, then tell its
   coder to re-read `nebula.md`, run check again and report.
5. Have one `spec-reviewer` agent review the changed phase before it runs again:
   spawn it with fresh context and give it only the repository path and the
   absolute paths to `nebula.md` and the phase file. Record it: `quasar agent <name> <phase> spec-reviewer <agent-id>`.

## Adding fix-up phases

If the final whole-nebula review finds problems, do not reopen finished phases.
Write new phases that fix them, with `depends_on` covering the phases they touch,
then validate and spec-review them like any other phase.

## Hardening nebulas

A hardening nebula, named `<nebula>-hardening` (or `-hardening-2`, ...), stops
mistakes that reviewers keep correcting by hand. It is planned from the dreamer's
`Harden:` items, usually by the `quasar:run` skill after a run, with the same steps as any
nebula, plus these rules:

- **One recurring mistake per phase, at the cheapest layer that will hold it.**
  First an API or structure change that makes the mistake impossible to express.
  Else a check (lint rule, test, type check) wired into commands the repository
  already runs, whose failure message names the fix. Guidance (agent or skill
  prompts, or the repository's `CLAUDE.md` or `AGENTS.md`) only when no check can
  decide it.
- **Add guidance; don't rewrite around it.** A guidance change adds context to
  the prompt (the rule, why it exists, and when it does not apply), stated in
  the changed text itself, and leaves the surrounding prompt as it was instead
  of rewriting it around the rule. Added context beats rewritten prompts, and
  a rule that gives its reason and limits is applied better to cases nobody
  listed.
- **Clean up the examples.** The same phase removes existing examples of the
  mistake from the repository, so agents stop copying them.
- **Prove it catches the original mistake.** Each phase's proof shows the new
  check failing on a reproduction of the original mistake (a test fixture, or the
  rejected commit's code when it is still reachable), with its message, and
  passing on the current code. For a guidance change, the proof shows the changed
  text.
- **Quote the Harden items as the Request.** `## Request` quotes each dreamer
  `Harden:` item the nebula was planned from, exactly, with the source
  `dreamer Harden item`: `> (2026-12-02, dreamer Harden item) <the item>`.
- **Quote the findings, briefly.** Each phase's Context names the findings it
  addresses as `<nebula> <phase> round <N>`, the form `quasar signals` reads back
  as quotes, so later dreams skip them and can see whether the mistake came back.
  Quote no more than a few words of any review or comment.
- **Offer it, never run it.** Hand-off always offers the `quasar:run` skill with
  `<name>` and never runs it, even when planning was started by the `quasar:run`
  skill: it is new scope the user hasn't seen. Planned from the `quasar:run`
  skill's "Dream and harden" step, it asks
  the user nothing (decide, and record each choice in Decisions), and its `base:`
  is the base branch of the nebula that produced it.

## Moonshot nebulas

A moonshot nebula, named `<slug>-moonshot`, takes one idea and turns it up to
11: it aims far past what seems reasonable, counts any real gain past a floor as
success, judges the attempt where its coder can't reach, and leaves the wins to
be distilled into small pull requests. It uses the same steps as any nebula,
plus these rules:

- **Opt-in.** Plan one only when the user asks for a moonshot. Never plan one
  unasked; normal nebulas stay as they are.
- **Stars and moon.** The starting point may be a stored idea (`I<n>` in the
  lessons file's `## Ideas`), a `Try:` line, or the user's words, and may be
  perfectly reasonable. Set two numbers on one measurement: the **target** (the
  stars), far past what seems reasonable (an order of magnitude, half the code,
  every case; a target that sounds reasonable is too small), and the **floor**
  (the moon), the smallest gain still worth distilling. Aiming for 100x and
  reaching 5x is a success when 5x is past the floor. Record the starting idea,
  the target and the floor in Decisions.
- **Name and Request.** Name it `<slug>-moonshot`. `## Request` quotes the idea
  with the source `idea I<n>` when it came from a stored idea, so the dreamer
  retires the idea once the attempt passes; otherwise it quotes the user's words.
- **Measure first.** Both numbers come from a command that prints the
  measurement. When no command does, the first phase builds it, and it lands:
  build it general-purpose and reusable, and keep it. Its proof prints the
  current number.
- **The attempt** is one phase with `lands: false` and, when there is a
  measurement phase, `depends_on` it. Its Context explicitly licenses boldness:
  rewrite or throw away existing designs, add dependencies, take any approach;
  nothing it writes is merged; keep pushing toward the target after the floor is
  passed, until a stop rule below says stop.
- **Where to stop.** Write three stop rules into the attempt's Context and
  Decisions: (1) the target is reached; (2) past the floor, gains stalled: three
  approaches in a row each improved the number by less than a step you set (10%
  by default); (3) a wall-time budget for the coder's work runs out (you set it;
  8 hours by default). The coder keeps a log of each approach, with its number
  and the time, in a file committed on the attempt's branch (for example
  `moonshot-log.md`, outside the frozen paths), and stops at the first rule that
  applies. The proof prints that log and the stop rule, so the result outlives
  the run's scratch notes. At a stop the attempt passes when the number is past
  the floor; below the floor it is a spec defect (below). The push past reason
  lives here and only here: aim absurdly high, but stop on the rules.
- **Done when** for the attempt, each judgeable by the reviewer:
  - the measurement reached the target; or it reached at least the floor and the
    committed log shows stop rule (2) or (3) was met (the reviewer reads the log
    in the diff);
  - the guard holds (the tests and behaviour the repository relies on, run as
    checks);
  - the gain is real: it comes from the measured work getting better, not from
    detecting the measurement, special-casing its inputs, or doing less work
    than the measurement assumes. The reviewer reads the diff for this.
- **Proof, before and after.** Two commands. Files carry over between commands,
  and each must fit the per-command limit: the nebula's `timeout:`, and at most
  900 seconds in the sandbox. The first measures "before" on the start commit
  in a temporary `git worktree add --detach "$(mktemp -d)/start"
  "$QUASAR_PHASE_START"` outside the checkout (running the repository's setup
  there first when the measurement needs dependencies or a build), removes that
  worktree again, and writes the number to
  `"$(git rev-parse --git-dir)/moonshot-before"`, outside the work tree. The
  second measures "after" on `HEAD`, prints the target, floor, before, after and
  the ratio, prints `floor pass` only when after is at least the floor relative
  to before, and exits nonzero below the floor. It also prints the committed log
  and the stop rule.
- **Guard.** Choose guard tests that check behaviour the repository relies on
  (public interfaces, end-to-end results), not internals the attempt is licensed
  to rewrite: freezing internal tests would forbid the attempt.
- **Frozen judge.** The attempt's `checks:` include `git diff --quiet
  "$QUASAR_PHASE_START" HEAD -- <paths>`, with the real paths of the
  measurement and of the guard's tests, so the attempt can't change what judges
  it. Measured from the commit the attempt started on, not the base, because a
  measurement built in the same nebula is already on the nebula branch. Changing
  the measurement is a separate phase or nebula.
- **Sandbox.** Run a moonshot with coders sandboxed (the sandbox runtime) when
  it is set up: checks and proof then run in a fresh guest the coder never
  touched, against a start commit quasar supplies, so the coder can't influence
  the judge. In the default runtime the same checks run, but a coder on the host
  could in principle tamper with the repository. In the sandbox runtime every
  phase declares `proof_labels`, because `verify` refuses a phase without them:
  the measurement phase `[measured]`, printing `measured pass` once its command
  printed a number; the attempt `[floor]`. Only `<label> pass` rows and exit
  statuses reach the host there, so **what the host vouches for is that the
  floor was reached, measured in a guest the coder never touched**. The
  numbers, whether the target was reached and the stop rule are the coder's own
  report: read them from the committed log on the host
  (`git show quasar-phases/<name>/<phase>:moonshot-log.md`), and say so wherever
  they are quoted. The measurement phase's printed number is likewise the
  coder's report in the sandbox. In the default runtime the proof's printed
  numbers are captured too.
- **Below the floor.** If a stop rule applies before the floor is reached, the
  coder reports a spec defect with the best number reached and what blocked it.
  You may lower the floor or stop ("Fixing a spec defect"), recording the number
  and why in Decisions; never by touching the frozen paths.
- **Distill.** After a moonshot runs, the next step, when the user asks, is a
  nebula named `<name>-distill`. Its Request quotes the user's ask. On the host,
  read the attempt: its branch `quasar-phases/<name>/<phase>`
  (`git diff <start>..<branch>`, where `<start>` is the phase's `start_sha` from
  `quasar status <name> --json`), its committed log, and its proof
  (`proofs/<phase>.md` in the moonshot's folder). Each distill phase's Context
  then quotes what its coder needs: the paths, the relevant hunks or a summary
  of the approach, and the numbers. Coders don't read the attempt's branch
  themselves, since a sandboxed coder has no host refs. Each phase ports one win
  as a small change that lands, with before and after as proof (the same
  `$QUASAR_PHASE_START` method) and the guard and frozen check as checks. Where
  the measurement can't decide a win (a prompt or process change), the phase
  settles it with `quasar experiment` and a decision rule written in Decisions
  before any data. Don't run `quasar clean --all` on the moonshot until the
  distill has run: it deletes the attempt's branch.
- **PR shape.** The moonshot: `single` when a measurement phase lands, `none`
  when nothing lands. With `single`, the PR body carries the attempt's proof
  (numbers, log, stop rule) through `quasar summary`; that is intended, as the
  existence proof reviewers should see, so the log must hold nothing private.
  The distill: whatever fits, usually `stacked`.
