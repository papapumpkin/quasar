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

`quasar` below means the script `"${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py"`. Run it
directly from inside the repository, as one quoted path:
`"${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py" status <name>`. If you keep it in a
variable, store only the path and run `"$Q" status <name>`. zsh doesn't split
variables, so a variable holding `python3 <path>` fails. Never run a bare `quasar`:
it could be an older program. The file format is in `${CLAUDE_PLUGIN_ROOT}/skills/nebula/FORMAT.md`;
read it before writing anything. It covers everything you need, so don't read
`quasar.py`.

- **Never run a command that can wait forever.** No editors, pagers, prompts or
  watch modes. Add `< /dev/null` to anything that might read input (never a bare
  `cat`), and use your shell tool's time limit. macOS has no `timeout` command. Your
  shell may be zsh with the user's aliases, so don't keep a multi-word command in a
  variable or give a shell function a short name like `g`.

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
  edge.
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
   Work out how each phase's result can be shown running: that becomes its proof.
   Don't prototype the phases or rehearse their merges: that's the coders' job.
3. **Name it** in kebab-case and run `quasar dir <name>` to get the folder.
4. **Write `nebula.md`**, then the phase files in `phases/`.
5. **Validate:** `quasar validate <name>`. Fix every error.
6. **Spec review.** In one message, spawn one `quasar:spec-reviewer`
   agent per phase plus one more for the whole nebula, all in parallel. Give each
   only the absolute paths to `nebula.md` and its phase file (or the `phases/`
   folder for the whole-nebula review) and the repository path. Pass no summary of
   this conversation: the point is to see what the files alone convey.
7. **Fix the gaps they find.** Add missing context, sharpen criteria, add
   dependency edges. Where you disagree with a finding, add a line to Decisions
   saying why. Re-validate, and re-review any phase you changed substantially.
8. **Hand off.** Tell the user the nebula's name, its phases and their
   dependency order in a few lines. If they asked you to build the work, not just
   plan it, continue straight into the `quasar:run` skill; otherwise offer
   `/quasar:run <name>`.

## Fixing a spec defect

A coder reports a spec defect when a criterion is contradictory, impossible or
wrong for the code as it really is. You are probably not the session that wrote
the nebula, so rebuild your memory from the files first:

1. Read `nebula.md` (especially Decisions), the phase file, the defect report,
   `quasar status <name>` and the code on the `quasar/<name>` branch.
2. Decide the smallest correct fix: adjust a criterion or contract, add missing
   context, split the phase, or change dependent phases that inherit the same
   mistake. Never weaken a criterion just to let the work pass; fix it to say
   what is actually needed.
3. Append a Decisions entry: what was wrong, what changed, why.
4. Run `quasar validate <name>`, then `quasar set <name> <phase> pending`. If you
   changed anything in `nebula.md` besides Decisions, every other running phase
   must accept it too: run `quasar start <name> <phase>` for each, then tell its
   coder to re-read `nebula.md`, run check again and report.
5. Have one `quasar:spec-reviewer` agent review the changed phase before it runs again.

## Adding fix-up phases

If the final whole-nebula review finds problems, do not reopen finished phases.
Write new phases that fix them, with `depends_on` covering the phases they touch,
then validate and spec-review them like any other phase.
