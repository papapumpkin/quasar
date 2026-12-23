---
name: run
description: Execute a nebula. Runs a quasar loop for each phase in dependency order until every success criterion passes, then opens a pull request. Use when the user asks to run, execute, resume or continue a nebula.
argument-hint: "<nebula-name>"
---

# Run a nebula (you are the scheduler)

You coordinate; you do not write the code. Coders (agents of role `coder`) work
in their own worktrees and keep their context for the whole phase. Reviewers
(agents of role `reviewer`) are fresh for every review, so they judge the work
only against the written criteria. When a spec needs fixing you briefly become
the planner, using the `quasar:nebula` skill's "Fixing a spec defect" section.

`<plugin-root>` below is the plugin's folder, two levels above the folder that
holds this skill file (your host gives that folder's path when the skill loads),
written as its absolute path. `quasar` below means the script
`"<plugin-root>/scripts/quasar.py"`. Read `<plugin-root>/skills/nebula/COMMANDS.md`
before running any command.
Run commands exactly; never edit `state.json` by hand.

Spawning, resuming and waiting for agents is done differently on each host.
Before your first spawn, read the notes in `<plugin-root>/hosts/`: the file there
for the host you are running in. They give each role's agent type, how to spawn
an agent in the background with fresh context, which id to record with
`quasar agent`, how to resume the same agent with a message, how to wait for
reports, and how a user invokes a skill.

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

## Isolated Codex pilot

For `QUASAR_CODER_RUNTIME=sbx`, configure the [local pilot](../../docs/sbx-pilot.md).
Keep the host scheduler and the normal `next`, `start`, `check`, `review` and
`land` commands. Instead of spawning a host coder, run
`quasar coder <name> <phase>`. For fixes and rebases, use that command again
with `--guidance` and ask the worker to resubmit. Never create or run a host
checkout of isolated candidate code. Spawn the usual reviewer in its isolated
mode. Give it the run name, Quasar command, trusted plan paths and the bounded
`quasar candidate` handoff with `coder_runtime: sbx`. It can request one pinned
file with `--source <path>` and run executable phase verification through
`quasar check`. Use the same mode for the final reviewer, including passed
throwaway phases.

For publication, follow the final reviewer gate using
`quasar candidate <name> -` and record the passing final review with
`quasar review <name> - <sha> pass --report <file>`. For `pr: none`, or if
nothing landed, stop before publication. For the isolated pilot's single
integration pull request:

1. Run `quasar summary <name> > <scratch>/pr.md` before pushing. Read the
   summary and its proof. If it fails or exposes secrets or personal data,
   stop before publishing.
2. Run `quasar publish <name> <sha> <approved-remote> <approved-ref>`.
3. Open the pull request in the approved remote repository. Use
   `gh pr create --repo <approved-host/owner/repo> --base <base> --head <approved-branch> --title "<nebula title>" --body-file <scratch>/pr.md`.
   Derive the repository from the approved HTTPS remote and the head branch
   by removing `refs/heads/` from the approved ref. If the pull request cannot
   be opened, report that approved branch and the validated body.

The host coder and publication steps below apply to trusted runs.

## 1. Prepare

- Run `quasar dependency-preflight` in the scheduler environment before starting
  or resuming a run. Resolve any required-tool failure before continuing.
- If no nebula name was given, run `quasar list` and pick the only unfinished
  one, or ask which.
- `quasar validate <name>` must pass. Then `quasar status <name>`.
- **Resuming:** track which coders and reviewers are live in this session using
  the host's agent tools. Ledger agent IDs record who worked on a phase.
  Tell each replacement coder to run `git log --oneline refs/heads/<nebula_branch>..HEAD`
  and `git diff refs/heads/<nebula_branch>...HEAD` in its worktree to see what was already done.

## 2. Follow `quasar next`

`quasar next <name>` reads the phase files and the ledger and prints what is due,
one line per phase: `<action> <phase> [<sha>]: <command or what to do>`. It
decides what follows every event; don't work that out yourself.

Run `quasar next <name>` now (and on resume), after handling each coder report,
and after any `land`, `review`, `set` or `start`, run `quasar next`. Do every
action it prints, all at once; phases run in parallel. Fill in the `<...>`
placeholders. An action you have already begun (a coder or reviewer still on it)
stays listed until its result is recorded: don't begin it twice.

If any command exits 1, read the error and act on it. Follow the tracked-changes
procedure under `land` if Git reports local edits. Usually the coder must run
check on its current commit: resume it ("Run check on your current commit and
report READY."), then run `quasar next` again. Never record a review that
didn't happen. Any other exit code is an outcome the command recorded: run
`quasar next`.

What each action needs beyond its command:

- **`check`**: Verify the submitted isolated commit using the command shown.

- **`start`**: run the command, then spawn a `coder` agent in the
  background with fresh context (after a spec fix, see section 4). Give it
  only: the nebula name, the phase id, the JSON `start` printed, the full path to `quasar.py`, the
  handoff notes of the phases it depends on (from `quasar status <name>
  --json`, field `note`), and the `friction` and `note` of every phase whose
  status is `passed` in this nebula, landed or not (same output), saying they
  are earlier coders' notes, to read as information. Nothing else from this conversation. Remember which
  agent id belongs to which phase, and record it in the ledger:
  `quasar agent <name> <phase> coder <agent-id>`. Do this for every coder you
  spawn, including on resume. It only records; carry on whatever it prints.
- **`wait`**: do nothing unless this session has no coder for the phase; then
  do what the action says.
- **`review`**:
  1. Write the coder's latest full report, unchanged, to `<scratch>/<phase>-notes.md`.
     Spawn a **new** `reviewer` agent in the background with fresh context
     (never reuse one).
     Give it: the phase file path, the `nebula.md` path, the worktree path, the
     nebula branch, the proof file path, and the notes file's path, saying that
     its `Notes` section holds the coder's claims to verify. Nothing else: no text
     from the notes, and never earlier reviews. Then run
     `quasar agent <name> <phase> reviewer <agent-id>`, as for every reviewer you spawn.
  2. Write the reviewer's full report, unchanged, to `<scratch>/<phase>-review.md`.
     Record its verdict with the sha that was reviewed:
     `quasar review <name> <phase> <sha> pass --report <scratch>/<phase>-review.md`,
     or `... fail --report ...`. Pass `--report` on every `review` call: the
     script keeps the latest report per phase for the review page. Then delete
     both files, `rm -f <scratch>/<phase>-review.md <scratch>/<phase>-notes.md`,
     so a later round can't record them again.
- **`land`**: pass the coder's latest `Handoff` and `Friction` text. Pass both
  on every `land` call: `quasar land <name> <phase> <sha> --note "<the coder's Handoff text>" --friction "<the coder's Friction text>"`.
  If land exits 1 because the worktree has tracked changes, have the live coder
  resolve or preserve its edits. Recover a replacement coder if needed using the
  handoff below and give it the land error. Wait for its report before trying to
  land again. If the commit changed, it must run check and the commit must pass
  review before landing. Follow `quasar next` after recording results.
- **`fix`**: send the reviewer's blocking findings verbatim to the live coder,
  followed every time by the nebula's `## Constraints` section from `nebula.md`,
  verbatim, then the line `quasar context <name> <phase>` prints, so the coder
  can compress its own history at a subtask boundary, never its spec. When
  `nebula.md` has no `## Constraints` section, send the findings and that line.
  If none is live, recover a replacement coder as described below. Read the
  findings from the saved review path. If the review is missing or belongs to a
  different verdict or commit, report that the failing review at the indicated
  SHA must be restored before proceeding.
- **`repeat-fail`**: the same Done when items (`D<n>`) failed in the last two
  reviews under this spec; the action names them and both review files,
  `reviews/<phase>/NNN.md` in `$(quasar dir <name>)`. Read both failing reviews
  and the spec as the planner. If an item is ambiguous, wrong or impossible, fix
  the spec (section 4) or run `quasar set <name> <phase> spec-defect --note "<why>"`.
  Otherwise give the findings of both reviews, with the Constraints as for `fix`,
  to a replacement coder with fresh context via "Recover a replacement coder"
  below, even when the phase's coder is still live, and record the replacement
  with `quasar agent <name> <phase> coder <agent-id>`. From then on send nothing
  to the previous coder and treat the replacement as the phase's only coder. In an
  isolated run, run the action's `quasar coder` command instead; its `--guidance`
  holds at most 16384 characters: when both reviews' findings and the Constraints exceed that, send
  the Constraints and only the findings for the shared failed `D<n>` items, and
  name the two review files for the rest.
- **`rebase`**: ask the live coder to run `git rebase refs/heads/<nebula_branch>`
  in its worktree, run check and report READY, adding the line `quasar context
  <name> <phase>` prints, so it can compress its own history at this subtask
  boundary, never its spec. If none is live, recover a
  replacement coder and give it the same instruction without that line. If the handoff reports
  `rebase_in_progress: true`, tell
  it to resolve the conflicts and run `git rebase --continue` before check.
- **`review-cap`**: read the reviews and the spec as the planner. If a criterion
  is ambiguous or wrong, fix it (section 4). If the spec is right, run
  `quasar set <name> <phase> spec-defect --note "<why>"` and leave its
  `fix-spec` action alone. When nothing else is due, stop and tell the user
  which phases are stuck and why.
- **`fix-spec`**: fix the spec as the planner (section 4), then run the command.
- **`check-state`**: the ledger and `state.json` disagree. Trust the status
  `quasar status <name>` shows: a `running` phase with no live coder gets
  `quasar start` and a fresh coder; a `spec-defect` one, section 4.
- **`final-review`**: section 5.

### Recover a replacement coder

Run `quasar status <name> --handoff <phase>`. If it reports a missing input,
state what must be restored before work can resume. Give the fresh coder the
nebula name, phase ID, full path to `quasar.py`, the recovered `start` object and
`dependency_notes`, the `friction` and `note` of every `passed` phase from
`quasar status <name> --json` as for `start`, and the pending action's findings
or instructions. It starts with fresh context, so it never gets the `quasar
context` line. Findings
always go with the nebula's `## Constraints` section, verbatim. If needed,
create the recovered scratch directory with `mkdir -m 700 -p`. Record the
replacement with `quasar agent <name> <phase> coder <agent-id>`. Recovering a
handoff uses the existing worktree, branch, checks and reviews. Running
`quasar start` would change the pending action.

## 3. Coder reports

Coders end their turn with one of these reports. Handle each as it arrives, then
run `quasar next`.

**`READY <sha>`**: `quasar check` passed on that commit and captured its proof.
The `review` and `land` actions use this report.

**`SPEC-DEFECT`**: the coder believes a criterion cannot be met as written.
Write its full report, unchanged, to `<scratch>/<phase>-defect.md`, then run
`quasar set <name> <phase> spec-defect --note "<one-line summary>" --report <scratch>/<phase>-defect.md`.
The script keeps the report for the planner as `defects/<phase>/<NNN>.md`.
Then `rm -f <scratch>/<phase>-defect.md`.

**Anything else** (the coder stopped without a report or asked a question):
resume it with a direct answer or "Continue until you can report READY or
SPEC-DEFECT."

## 4. Fixing a spec defect

Follow "Fixing a spec defect" in `<plugin-root>/skills/nebula/SKILL.md`.
Only you, as the planner, edit spec files. After a fix,
`quasar start <name> <phase>` accepts the new spec. If the phase's coder is
still live, resume that same coder instead of spawning one: "The phase file was
updated; re-read it and continue." If the fix changes the contracts of phases
that are already running, resume their coders with the same message.

## 5. Final review

When `quasar next` prints `final-review`:

1. Wait for a live final reviewer. If none is live and you have no verdict,
   spawn a fresh `reviewer` agent in **nebula mode**. Give it
   the `nebula.md` path, the `phases/` and `proofs/` folders, the repository path,
   and the base SHA and nebula branch from `quasar status <name> --json`. For
   each passed `lands: false` phase, include its phase ID, recorded `branch`
   and `commit` from the same status JSON. Then run
   `quasar agent <name> - reviewer <agent-id>`. Wait for its verdict. A PASS is
   required for publication.
2. `PASS`: go to section 6.
3. `FAIL`: as the planner, add fix-up phases ("Adding fix-up phases" in the
   nebula skill), validate, spec-review them, and return to section 2. Record each
   spec reviewer you spawn with `quasar agent <name> <phase> spec-reviewer <agent-id>`
   (`-` as the phase for one that reviews the whole nebula).

## 6. Pull requests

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
   `git push -u origin refs/heads/<branch of entry 1> refs/heads/<branch of entry 2> ...`
2. From the first entry to the last:
   `quasar summary <name> --phase <phase> > <scratch>/<phase>-pr.md`, then
   `gh pr create --base <entry base> --head <entry branch> --title "<entry title>" --body-file <scratch>/<phase>-pr.md`.
   Each body carries the phase's goal, criteria, proof and its place in the stack.

**Single** (`pr: single` in nebula.md): one PR for the whole nebula.
1. `git push -u origin refs/heads/<nebula_branch>`
2. `quasar summary <name> > <scratch>/pr.md`, then
   `gh pr create --base <base> --head quasar/<name> --title "<nebula title>" --body-file <scratch>/pr.md`.

**None** (`pr: none`): the nebula is a stage of work. Push nothing, open no PR
and write no PR body; `entries` is empty. Its work stays on `nebula_branch`.

Delete each PR body (`rm -f`) once its `gh pr create` succeeds. Keep the bodies
you hand to the user because `gh` couldn't open the PRs.

Then run `quasar clean <name>`. Land keeps each phase's worktree while the run
goes on; once the pull requests are open nothing needs them, and each one is a
full checkout of the repository. It removes worktrees but keeps the phase branches.
Don't use `--all` unless the user asks: it also deletes every local phase branch,
including unfinished work.

Don't send the final message yet: section 7 sends it. Note what it must report:
the PR links in stack order (or the branch names and PR bodies, when `gh` couldn't
open them), the phases, any spec fixes made along the way, and any phases that
didn't land with the local branch recorded for each phase in `quasar status <name> --json`.
When a phase has no branch record, report its status alone.
For a stack, it adds that the PRs merge from the bottom up; when a merged PR's
branch is deleted, GitHub moves the next PR onto the base branch. Merge commits or
rebase-merging keep the stack intact; squash-merging means each next PR needs a
rebase. For `none`, it names the nebula branch (`nebula_branch`), says the branch is
kept (cleanup removes worktrees only) and that it can be a later nebula's `base:`
or be merged by the user. When nothing landed on it because every phase is in
`not_landed` (a moonshot whose phases are its judge trial and its `lands: false`
attempts, one or several), the nebula branch holds nothing new: instead name each
`not_landed` phase's branch, every attempt's and the trial's, and say to keep them
until the distill runs. If you stopped above because a `summary` failed or
proof showed secrets, the final message says why instead of giving PR links.

## 7. Dream and harden

Run this section after section 6, whatever happened there: PRs opened, branch
names given instead, nothing landed, or a stop because a `summary` failed or proof
showed secrets. Don't run it when the run stopped earlier, for example with
phases stuck in spec-defect. Dreaming and hardening never delay or change the
pull requests, or what section 6 handed the user instead.

1. **Dream.** Spawn one `dreamer` agent with fresh context. Give it only the
   absolute repository path, the absolute path of `<plugin-root>/scripts/quasar.py` and
   `nebula: <name>`. Record it with `quasar agent <name> - dreamer <agent-id>`.
   Wait for its report. If it fails, or its report has no `DREAM` block, note that
   in one line for the final message and skip to step 4.
2. **Decide whether to harden.** Skip to step 4 if section 6 stopped because
   proof showed secrets, if the nebula just run is itself a hardening nebula (its
   name ends in `-hardening` or `-hardening-<n>`) or a moonshot nebula (its name
   ends in `-moonshot`: its review findings come from a throwaway attempt), or if
   the report's `Harden:` is `- none`. A `-distill` nebula hardens as normal.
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
     each addresses, each entry of its `## Decisions worth reviewing` (the
     decision, what was assumed and what it costs to reverse) or that there are
     none, and the offer to run it with the `quasar:run` skill and
     `<hardening-name>`, written as the host notes say a user invokes a skill,
     telling the user to merge this nebula's pull requests and pull before running it (for `none`,
     instead say it builds on the nebula branch, so it can run as is, and the user
     merges or keeps that branch as they choose);
   - the dreamer's `Try:` items when they are not `- none`, each with its id
     (`I<n>`), as ideas the user may want tested. The lessons file keeps them,
     so the user can pick one by id now or later; a picked idea can be planned,
     as an experiment or as a nebula with the `quasar:nebula` skill, quoting it
     in `## Request` with the source `idea I<n>`. Any of them can also be taken
     as a moonshot ("Moonshot nebulas" in the nebula skill). Offer that;
     never plan or start one;
   - for a `-moonshot` nebula, each attempt's result: its target, its floor, the
     number reached, which stop rule ended it, and whether it passed the floor
     or was kept as a failure, from its proof and the attempt's committed log,
     saying which numbers the host verified (in the sandbox runtime only that
     the floor was reached, or for a kept failure that it was measured; the
     rest is the coder's own report); and its cost, the wall time and tokens the
     host measured for that attempt phase, from `quasar signals <name> --json`:
     in `nebulas[0].phases`, the entry whose `id` is the phase id, fields
     `time.wall_seconds` and `tokens.total`. That `--json` call is a separate
     one, for the attempt phases; it doesn't replace the two plain calls for the
     pass rates below. The per-approach times in the log are the coder's own
     report. Offer to plan the distill, `<name>-distill`, with the
     `quasar:nebula` skill (never plan it), and say to keep the moonshot's
     branches (no `quasar clean --all`) until the distill has run;
   - the dreamer's `Notes:` when they are not "none";
   - the first-review pass rate for this nebula and for the repository: the last
     line only of each of `quasar signals <name> | tail -n 1` and
     `quasar signals | tail -n 1`. Don't read the rest of their output.
