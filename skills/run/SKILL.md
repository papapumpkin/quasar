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

`quasar` below means the script `"${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py"`. Read
`${CLAUDE_PLUGIN_ROOT}/skills/nebula/COMMANDS.md` before running any command.
Run commands exactly; never edit `state.json` by hand.

The run's own files (the coder's notes, reviews, defect reports and PR bodies)
go in the nebula's scratch directory, called `<scratch>` below: the `scratch`
field `quasar start` prints. Where no `start` ran in this session (sections 5
and 6 of a resumed run), it is `$(quasar dir <name>)/scratch`; create it with
`mkdir -m 700 -p` if it is missing. Never write them inside a worktree, where
they could be committed.

No human approval is needed at any step: a person may approve the nebula on its
page, but never check or wait for that. Keep going until the pull request is
open or something truly outside your control stops you (no git remote, a
check that cannot run on this machine).

## 1. Prepare

- If no nebula name was given, run `quasar list` and pick the only unfinished
  one, or ask which.
- `quasar validate <name>` must pass. Then `quasar status <name>`.
- Start the fast judge's setup: run
  `quasar judge-setup > /tmp/quasar-judge-setup.log 2>&1` in the background (your
  shell tool's background option). Never wait for it and never read its output
  for any decision. It installs, starts and configures a local decision model,
  which can take many minutes the first time; the run goes on without it, and
  the judge's setup never delays or blocks the run, even if it fails.
- **Resuming:** a phase already `running` from an earlier session has no live
  coder. Run `quasar start <name> <phase>` (it reuses the worktree and keeps its
  commits) and spawn a fresh coder as below, telling it to read `git log` and
  `git diff quasar/<name>...HEAD` in the worktree to see what was already done.
  A phase in `spec-defect` needs the defect fixed first (section 4).

## 2. Start every ready phase

Run `quasar ready <name>`. For each phase listed:

1. `quasar start <name> <phase>`. It prints JSON with `worktree`, `branch`,
   `nebula_branch`, `spec`, `nebula_md`, `proof` (where the phase's proof
   will be recorded) and `scratch`.
2. Spawn a `quasar:coder` agent in the background. Give it: the nebula name,
   the phase id, the JSON above, the full path to `quasar.py`, and the handoff
   notes of the phases it depends on (from `quasar status <name> --json`, field
   `note`). Nothing else from this conversation.
3. Remember which agent ID belongs to which phase, and record it in the ledger:
   `quasar agent <name> <phase> coder <agent-id>`. Do this for every coder you
   spawn, including on resume. It only records; carry on whatever it prints.

Start all ready phases at once; they run in parallel.

## 3. The quasar loop: handle each coder report

Coders end their turn with one of these reports. Handle each as it arrives.

**`READY <sha>`**: the coder has committed, and `quasar check` passes and has
captured the phase's proof.
1. Write the coder's latest full report, unchanged, to `<scratch>/<phase>-notes.md`,
   then run `quasar judge-gate` (it reads only the config, so it is instant).
   - `gate: off` (the default): the flow below is unchanged.
   - `gate: on`: run the fast judge first and read its output:
     `quasar judge <name> <phase> <sha> --notes <scratch>/<phase>-notes.md 2>&1 || true`.
     Only if it printed the line `gate: pass`, run
     `quasar review <name> <phase> <sha> pass --by-judge`, `rm -f <scratch>/<phase>-notes.md`,
     and go to step 3 (land). Anything else (`gate: sampled` or `gate: review`, no
     `gate:` line, a non-zero exit, a cut-off or unconfigured judge, or
     `--by-judge` exiting 1) means review it as below; the judge has already run
     on this sha, so don't run it again.

   Spawn a **new** `quasar:reviewer` agent in the background (never reuse one). Give it: the phase
   file path, the `nebula.md` path, the worktree path, the nebula branch, the
   proof file path, and the notes file's path, saying that its `Notes` section
   holds the coder's claims to verify. Nothing else: no text from the notes, and
   never earlier reviews. Then run `quasar agent <name> <phase> reviewer <agent-id>`,
   as for every reviewer you spawn, including after `review pass` exits 1 and after
   `land` exits 4 below.

   While it works, run the fast judge on the same sha, unless the gate just did:
   `quasar judge <name> <phase> <sha> --notes <scratch>/<phase>-notes.md > /dev/null 2>&1 || true`.
   With the gate off this is shadow mode: nothing about the judge, its output or
   its records is ever used for any decision. Gate on or off, none of it is ever
   given to any agent. If the command is cut off or fails, carry on and record
   the review as normal. Do this every time you spawn a reviewer for a sha,
   including after `review pass` exits 1 and after `land` exits 4 below, always
   before recording that review; those re-reviews start at step 1, gate check
   included. The user compares the two judges later with
   `quasar judge-report <name>`.
2. Write the reviewer's full report, unchanged, to `<scratch>/<phase>-review.md`.
   Record its verdict with the sha that was reviewed:
   `quasar review <name> <phase> <sha> pass --report <scratch>/<phase>-review.md`,
   or `... fail --report ...`. Pass `--report` on every `review` call except
   `--by-judge`: the script keeps the latest report per phase for the review
   page. Then delete both files,
   `rm -f <scratch>/<phase>-review.md <scratch>/<phase>-notes.md`, so a later
   round can't record them again.
   - `pass`, exit 1: the commit's checks or proof aren't current. Resume the coder:
     "Run check on your current commit and report READY." Then review the sha it
     reports as in step 1: the gate, or a new reviewer and the fast judge.
   - `fail`, exit 0: resume the same coder with SendMessage (its agent ID) and
     send the reviewer's blocking findings verbatim. It fixes them and reports again.
   - `fail`, exit 5: the phase has failed 5 reviews. Read the reviews and the spec
     as the planner. If a criterion is ambiguous or wrong, fix it (section 4), then
     run `quasar start <name> <phase>` to accept the new spec and resume the same
     coder: "The phase file was updated; re-read it and continue." If the
     spec is right, run `quasar set <name> <phase> spec-defect --note "<why>"` and
     keep running the other phases. When nothing else can run, stop and tell the
     user which phases are stuck and why.
3. On `pass`, run `quasar land <name> <phase> <sha> --note "<the coder's Handoff text>"`:
   - Exit 0: the phase passed. Go back to section 2, since new phases may be ready.
     For a `lands: false` phase this records the pass without moving the nebula branch.
   - Exit 3: another phase landed first. Resume the coder: "Rebase onto
     `<nebula_branch>`, run check, report READY." `land` that new sha with no
     reviewer: the review carries over if the phase's changes are identical.
   - Exit 4: the sha needs a review. Review it as in step 1 (the gate, or a new
     reviewer and the fast judge), then `review` and `land` again as above.
   - Exit 1: read the error. Usually the coder must run check on its current
     commit: resume it, then retry. Never record a review that didn't happen.

**`SPEC-DEFECT`**: the coder believes a criterion cannot be met as written.
1. Write the coder's full report, unchanged, to `<scratch>/<phase>-defect.md`, then run
   `quasar set <name> <phase> spec-defect --note "<one-line summary>" --report <scratch>/<phase>-defect.md`.
   The script keeps the report for the planner as `defects/<phase>/<NNN>.md`.
   Then `rm -f <scratch>/<phase>-defect.md`.
2. Fix the spec as the planner (section 4).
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

1. Spawn one fresh `quasar:reviewer` in **nebula mode**, always: the gate never
   replaces this review. Give it the `nebula.md`
   path, the `phases/` and `proofs/` folders, the repository path, the base sha and the nebula
   branch (both from `quasar status <name> --json`). Then run
   `quasar agent <name> - reviewer <agent-id>`.
2. `PASS`: go to section 6.
3. `FAIL`: as the planner, add fix-up phases ("Adding fix-up phases" in the
   nebula skill), validate, spec-review them, and return to section 2. Record each
   spec reviewer you spawn with `quasar agent <name> <phase> spec-reviewer <agent-id>`
   (`-` as the phase for one that reviews the whole nebula).

## 6. Pull requests and cleanup

Run every command here from the repository, not a worktree, and run each one
separately, so that if one is denied the others still run. If `gh` isn't available
or can't open PRs for this remote, push the branches and give the user the branch
names and PR bodies instead (not for `none`, which pushes nothing).

Run `quasar stack <name>`. It prints JSON with `mode` (the nebula's `pr:`:
`stacked`, `single` or `none`), `base`, `nebula_branch` and `entries`: the
phases in the order they landed, each with its `branch`, the `base` its PR
targets, and its `title`. Phases in `not_landed` passed with `lands: false`.
They have no entry and no pull request, and their branches are never pushed;
`quasar summary` puts their proof in the right PR body. If `entries` is empty
and `mode` isn't `none`, nothing landed: open no pull request, and report each
phase's proof to the user.

If the user asks at any point in the run for another PR shape, change `pr:` as
"Pull request shape" in the nebula skill says; no phase restarts. The shape is
read only here, so a change made before this section takes effect.

Before pushing anything, write every PR body with the `quasar summary` commands
below and read the proof in each one. If a command fails, or the proof shows
secrets or personal data, stop: push nothing and open no pull request, and go to
section 7, whose final message tells the user why.

**Stacked (the default):** one PR per phase, each built on the one before.
1. Push every phase branch in one command:
   `git push -u origin <branch of entry 1> <branch of entry 2> ...`
2. From the first entry to the last:
   `quasar summary <name> --phase <phase> > <scratch>/<phase>-pr.md`, then
   `gh pr create --base <entry base> --head <entry branch> --title "<entry title>" --body-file <scratch>/<phase>-pr.md`.
   Each body carries the phase's goal, criteria, proof and its place in the stack.

**Single** (`pr: single` in nebula.md): one PR for the whole nebula.
1. `git push -u origin quasar/<name>`
2. `quasar summary <name> > <scratch>/pr.md`, then
   `gh pr create --base <base> --head quasar/<name> --title "<nebula title>" --body-file <scratch>/pr.md`.

**None** (`pr: none`): the nebula is a stage of work. Push nothing, open no PR
and write no PR body; `entries` is empty. Its work stays on `nebula_branch`.

Delete each PR body (`rm -f`) once its `gh pr create` succeeds. Keep the bodies
you hand to the user because `gh` couldn't open the PRs.

Then run `quasar clean <name>`. It removes worktrees but keeps the phase branches.
Don't use `--all` unless the user asks: it also deletes every local phase branch,
including unfinished work.

After `quasar clean`, run `quasar judge-stop > /dev/null 2>&1 || true`. It unloads
the judge's model and stops its server if setup started it. Run it too if the run
stops early, for any reason, after `judge-setup` was started.

Don't send the final message yet: section 7 sends it. Note what it must report:
the PR links in stack order (or the branch names and PR bodies, when `gh` couldn't
open them), the phases, any spec fixes made along the way, and any phases that
didn't land with the local branch each one's work is on (`quasar/<name>--<phase>`).
For a stack, it adds that the PRs merge from the bottom up; when a merged PR's
branch is deleted, GitHub moves the next PR onto the base branch. Merge commits or
rebase-merging keep the stack intact; squash-merging means each next PR needs a
rebase. For `none`, it names the nebula branch (`nebula_branch`), says the branch is
kept (cleanup removes worktrees only) and that it can be a later nebula's `base:`
or be merged by the user. If you stopped above because a `summary` failed or
proof showed secrets, the final message says why instead of giving PR links.

## 7. Dream and harden

Run this section after section 6, whatever happened there: PRs opened, branch
names given instead, nothing landed, or a stop because a `summary` failed or proof
showed secrets. Don't run it when the run stopped earlier, for example with
phases stuck in spec-defect. Dreaming and hardening never delay or change the
pull requests, or what section 6 handed the user instead.

1. **Dream.** Spawn one `quasar:dreamer` agent. Give it the absolute repository
   path, the absolute path of `${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py` and
   `nebula: <name>`. Record it with `quasar agent <name> - dreamer <agent-id>`.
   Wait for its report. If it fails, or its report has no `DREAM` block, note that
   in one line for the final message and skip to step 4.
2. **Decide whether to harden.** Skip to step 4 if section 6 stopped because
   proof showed secrets, if the nebula just run is itself a hardening nebula (its
   name ends in `-hardening` or `-hardening-<n>`), or if the report's `Harden:`
   is `- none`.
3. **Plan a hardening nebula** from the `Harden:` items with the `quasar:nebula`
   skill, following its "Hardening nebulas" section. Name it `<name>-hardening`;
   if `quasar list` already shows that name, use `<name>-hardening-2`, then `-3`,
   and so on. Set its `base:` to the base branch
   of the nebula that just ran (`base` in `quasar status <name> --json`), because
   the hardening work belongs on top of that nebula's merged code. For `none`
   there is no merge: set `base:` to the nebula branch (`nebula_branch`,
   `quasar/<name>`) and `pr: none`, since that branch exists only locally, with a
   Decisions line saying so. Ask the user
   nothing: decide, and record each choice in its Decisions. Run the planner's
   steps through 7 (validate, spec review, fix the gaps, re-validate). Never run
   it.
4. **Send the final message.** In one message, tell the user:
   - everything section 6 noted;
   - what the dream changed: the report's `Lessons:` line, or the one line saying
     the dreamer failed;
   - when a hardening nebula was planned: its name, its phases and the findings
     each addresses, and the offer `/quasar:run <hardening-name>`, telling the user
     to merge this nebula's pull requests and pull before running it (for `none`,
     instead say it builds on the nebula branch, so it can run as is, and the user
     merges or keeps that branch as they choose);
   - the dreamer's `Notes:` when they are not "none";
   - the first-review pass rate for this nebula and for the repository: the last
     line only of each of `quasar signals <name> | tail -n 1` and
     `quasar signals | tail -n 1`. Don't read the rest of their output.
