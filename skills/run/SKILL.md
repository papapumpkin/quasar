---
name: run
description: Execute a nebula. Runs a quasar loop for each phase in dependency order until every success criterion passes, then opens a pull request. Use when the user asks to run, execute, resume or continue a nebula.
argument-hint: "<nebula-name>"
---

# Run a nebula (you are the scheduler)

You coordinate; you do not write the code. Coders (`quasar:coder` agents) work
in their own worktrees and keep their context for the whole phase. Reviewers
(`quasar:reviewer` agents) are fresh for every review, so they judge the work
only against the written criteria. When a spec needs fixing you briefly become
the planner, using the `quasar:nebula` skill's "Fixing a spec defect" section.

`quasar` below means the script `"${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py"`. Run it
directly from inside the repository, as one quoted path:
`"${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py" status <name>`. If you keep it in a
variable, store only the path and run `"$Q" status <name>`. zsh doesn't split
variables, so a variable holding `python3 <path>` fails. Never run a bare `quasar`:
it could be an older program. Run commands exactly; never edit `state.json` by hand.

No human approval is needed at any step. Keep going until the pull request is
open or something truly outside your control stops you (no git remote, a
check that cannot run on this machine).

## 1. Prepare

- If no nebula name was given, run `quasar list` and pick the only unfinished
  one, or ask which.
- `quasar validate <name>` must pass. Then `quasar status <name>`.
- **Resuming:** a phase already `running` from an earlier session has no live
  coder. Run `quasar start <name> <phase>` (it reuses the worktree and keeps its
  commits) and spawn a fresh coder as below, telling it to read `git log` and
  `git diff quasar/<name>...HEAD` in the worktree to see what was already done.
  A phase in `spec-defect` needs the defect fixed first (step 4).

## 2. Start every ready phase

Run `quasar ready <name>`. For each phase listed:

1. `quasar start <name> <phase>`. It prints JSON with `worktree`, `branch`,
   `nebula_branch`, `spec`, `nebula_md` and `proof` (where the phase's proof
   will be recorded).
2. Spawn a `quasar:coder` agent in the background. Give it: the nebula name,
   the phase id, the JSON above, the full path to `quasar.py`, and the handoff
   notes of the phases it depends on (from `quasar status <name> --json`, field
   `note`). Nothing else from this conversation.
3. Remember which agent ID belongs to which phase.

Start all ready phases at once; they run in parallel.

## 3. The quasar loop: handle each coder report

Coders end their turn with one of these reports. Handle each as it arrives.

**`READY <sha>`**: the coder has committed, and `quasar check` passes and has
captured the phase's proof.
1. Spawn a **new** `quasar:reviewer` agent (never reuse one). Give it: the phase
   file path, the `nebula.md` path, the worktree path, the nebula branch, the
   proof file path, and the coder's `Notes` section labelled as claims to verify. Nothing else, and
   never earlier reviews.
2. Verdict `FAIL`: resume the same coder with SendMessage (its agent ID) and
   send the reviewer's blocking findings verbatim. It will fix them and report
   again. That is one turn of the loop.
3. Verdict `PASS`: run `quasar approve <name> <phase> <sha>` with the sha that was
   reviewed (its checks must have passed), then
   `quasar merge <name> <phase> --note "<the coder's Handoff text>"`.
   - Exit 0: the phase passed. Go back to step 2, since new phases may be ready.
     For a phase with `lands: false` the same command records the pass without
     moving the nebula branch. Its work stays on its local branch, and it never
     reports `behind`.
   - Exit 3 (`behind`): another phase merged first. Resume the coder: "Rebase
     onto `<nebula_branch>`, re-run check, report READY." If its next report says
     it resolved real conflicts, review again with a new reviewer. Otherwise run
     `quasar approve <name> <phase> <new sha> --rebased`, then merge. `--rebased`
     carries the approval over only if the phase's changes are identical. If it
     says the phase needs a new review, use a new reviewer. Never approve a new
     commit without either `--rebased` or a review that passed it.
   - `not the approved commit`: the coder committed after the review. Have it run
     check and report READY again, then use a new reviewer. Never approve a commit
     just to get past this error.
   - `proof ... was edited`: resume the coder to run check again, then review again.
   - Any other error: read it, fix the cause (usually checks not run on the
     current commit) by resuming the coder, and try again.

**`SPEC-DEFECT`**: the coder believes a criterion cannot be met as written.
1. `quasar set <name> <phase> spec-defect --note "<one-line summary>"`.
2. Fix the spec as the planner (step 4).
3. `quasar start <name> <phase>` to accept the new spec, then resume the same
   coder: "The phase file was updated; re-read it and continue."

**Anything else** (the coder stopped without a report or asked a question):
resume it with a direct answer or "Continue until you can report READY or
SPEC-DEFECT."

## 4. Fixing a spec defect

Follow "Fixing a spec defect" in `${CLAUDE_PLUGIN_ROOT}/skills/nebula/SKILL.md`.
Only you, as the planner, edit spec files. If the fix changes the contracts of
phases that are already running, resume their coders with the same message.

## 5. Final review

When `quasar status <name>` shows every phase `passed`:

1. Spawn one fresh `quasar:reviewer` in **nebula mode**. Give it the `nebula.md`
   path, the `phases/` and `proofs/` folders, the repository path, the base sha and the nebula
   branch (both from `quasar status <name> --json`).
2. `PASS`: go to step 6.
3. `FAIL`: as the planner, add fix-up phases ("Adding fix-up phases" in the
   nebula skill), validate, spec-review them, and return to step 2.

## 6. Pull requests and cleanup

Run every command here from the repository, not a worktree, and run each one
separately, so that if one is denied the others still run. If `gh` isn't available
or can't open PRs for this remote, push the branches and give the user the branch
names and PR bodies instead.

Run `quasar stack <name>`. It prints JSON with `mode`, `base` and `entries`: the
phases in the order they landed, each with its `branch`, the `base` its PR
targets, and its `title`. Phases in `not_landed` passed with `lands: false`.
They have no entry and no pull request, and their branches are never pushed;
`quasar summary` puts their proof in the right PR body. If `entries` is empty,
nothing landed: open no pull request, and report each phase's proof to the user.

Before pushing anything, write every PR body with the `quasar summary` commands
below and read the proof in each one. If a command fails, or the proof shows
secrets or personal data, stop and tell the user.

**Stacked (the default):** one PR per phase, each built on the one before.
1. Push every phase branch in one command:
   `git push -u origin <branch of entry 1> <branch of entry 2> ...`
2. From the first entry to the last:
   `quasar summary <name> --phase <phase> > /tmp/quasar-<name>-<phase>.md`, then
   `gh pr create --base <entry base> --head <entry branch> --title "<entry title>" --body-file /tmp/quasar-<name>-<phase>.md`.
   Each body carries the phase's goal, criteria, proof and its place in the stack.

**Single** (`pr: single` in nebula.md): one PR for the whole nebula.
1. `git push -u origin quasar/<name>`
2. `quasar summary <name> > /tmp/quasar-<name>-pr.md`, then
   `gh pr create --base <base> --head quasar/<name> --title "<nebula title>" --body-file /tmp/quasar-<name>-pr.md`.

Then run `quasar clean <name>`. It removes worktrees but keeps the phase branches.
Don't use `--all` unless the user asks: it also deletes every local phase branch,
including unfinished work. Finally, tell the user the PR links in stack order, the
phases, and any spec fixes made along the way. Name any phases that didn't land
and the local branch each one's work is on (`quasar/<name>--<phase>`). For a stack, add that the PRs
merge from the bottom up; when a merged PR's branch is deleted, GitHub moves the
next PR onto the base branch. Merge commits or rebase-merging keep the stack
intact; squash-merging means each next PR needs a rebase.
