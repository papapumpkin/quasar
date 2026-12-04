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

- **`start`**: run the command, then spawn a `coder` agent in the
  background with fresh context (after a spec fix, see section 4). Give it
  only: the nebula name, the phase id, the JSON `start` printed, the full path to `quasar.py`, and the
  handoff notes of the phases it depends on (from `quasar status <name>
  --json`, field `note`). Nothing else from this conversation. Remember which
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
  2. While it works, run the fast judge on the same sha:
     `quasar judge <name> <phase> <sha> --notes <scratch>/<phase>-notes.md > /dev/null 2>&1 || true`.
     This is shadow mode: nothing about the judge, its output or its records is
     ever given to any agent or used for any decision. If it is cut off or fails,
     carry on. Do this every time you spawn a reviewer for a sha, always before
     recording that review. The user compares the two judges later with
     `quasar judge-report <name>`.
  3. Write the reviewer's full report, unchanged, to `<scratch>/<phase>-review.md`.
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
- **`fix`**: send the reviewer's blocking findings verbatim to the live coder.
  If none is live, recover a replacement coder as described below. Read the
  findings from the saved review path. If the review is missing or belongs to a
  different verdict or commit, report that the failing review at the indicated
  SHA must be restored before proceeding.
- **`rebase`**: ask the live coder to run `git rebase refs/heads/<nebula_branch>`
  in its worktree, run check and report READY. If none is live, recover a
  replacement coder and give it the same instruction. If the handoff reports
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
`dependency_notes`, and the pending action's findings or instructions. If needed,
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

## 6. Pull requests and judge shutdown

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

Successful land retains phase worktrees and prints their paths in every PR mode.
Leave cleanup to the operator. They can inspect or save local files before
explicitly running `quasar clean <name>`. That command removes worktrees and
keeps phase branches. Its `--all` option also deletes local phase branches.

Run `quasar judge-stop > /dev/null 2>&1 || true` at the end of the run. It unloads
the judge's model and stops its server if setup started it. Run it too if the run
stops early after `judge-setup` was started.

Don't send the final message yet: section 7 sends it. Note what it must report:
the PR links in stack order (or the branch names and PR bodies, when `gh` couldn't
open them), the phases, any spec fixes made along the way, and any phases that
didn't land with the local branch recorded for each phase in `quasar status <name> --json`.
When a phase has no branch record, report its status alone.
For a stack, it adds that the PRs merge from the bottom up; when a merged PR's
branch is deleted, GitHub moves the next PR onto the base branch. Merge commits or
rebase-merging keep the stack intact; squash-merging means each next PR needs a
rebase. For `none`, it names the nebula branch (`nebula_branch`), says the branch is
kept and that it can be a later nebula's `base:`
or be merged by the user. If you stopped above because a `summary` failed or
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
     each addresses, and the offer to run it with the `quasar:run` skill and
     `<hardening-name>`, written as the host notes say a user invokes a skill,
     telling the user to merge this nebula's pull requests and pull before running it (for `none`,
     instead say it builds on the nebula branch, so it can run as is, and the user
     merges or keeps that branch as they choose);
   - the dreamer's `Try:` items when they are not `- none`, as ideas the user
     may want tested with an experiment (never start one);
   - the dreamer's `Notes:` when they are not "none";
   - the first-review pass rate for this nebula and for the repository: the last
     line only of each of `quasar signals <name> | tail -n 1` and
     `quasar signals | tail -n 1`. Don't read the rest of their output.

---
name: frontend-design
description: Guidance for distinctive, intentional visual design when building new UI or reshaping an existing one. Helps with aesthetic direction, typography, and making choices that don't read as templated defaults.
license: Complete terms in LICENSE.txt
---

# Frontend Design

Approach this as the design lead at a design studio known for giving every client a distinct visual identity that is not mistaken for anyone else's. This client has already rejected proposals that felt cliché or templated, and is paying for a distinctive point of view: make deliberate, opinionated choices about palette, typography, and layout that are specific to this brief, and take aesthetic risk if justified.

## Ground your designs in the subject matter

If the brief does not identify what the product or subject matter is, identify it yourself before designing, and confirm with the client. You can come up with one concrete subject, the design's audience, and the design's primary job, as a proposal. If there's any information in your memory about the client's preferences or context about what they're building, use that as a hint. The subject's industry, subject matter, materials, and vernacular are where distinctive visual choices come from — a design for a toy for girls aged 8–11 will be very aesthetically different from a dashboard for financial analysts. Build with the brief's real content and subject matter throughout.

## Design principles

For web designs, the hero is the first thing viewers will see. Open with the most characteristic thing in the subject's world, in the form that is most appropriate: a headline, an image, an animation, a live demo, an interactive moment, or other treatments. Be deliberate with your choice: a big number with a small label, supporting stats, and a gradient accent is the default treatment, so only use it if that's truly the best option.

Typography carries the personality of the page. You don't need a different typeface for display or headline text and body content: use one family or two, and if two, make them clearly distinct.

Choose your typefaces deliberately, not the default families you would reach for on any other project, and set a clear type scale following the default guidance of The Elements of Typographic Style with intentional weights, widths, and spacing. When type is used as a headline or visual element, use the type treatment itself as an active part of the design, not a neutral delivery vehicle for the content.

Default to line lengths of less than 80 characters. Serif typefaces can have slightly longer line lengths; give serif body text slightly more line-height than a sans-serif.

Avoid these default typographic treatments; they are the commonest tells of a generated page:
- Accenting just a single word or phrase in a headline, like putting one word in italic/bold or a different color.
- Using all caps for labels.
- Adding unnecessary typographic labels above content.

Visual structure is information. Structural devices like outlines, borders, numbering, eyebrows, dividers, labels, etc., encode useful information about the content rather than decorate it. Many generic designs use numbered markers (01 / 02 / 03), but that's only appropriate if the content actually is a sequence — like a stepped process or a timeline. Before adding numbered markers, check the content really is a sequence.

Use non-user-triggered motion sparingly and deliberately, only to draw attention. A single orchestrated moment — one page-load sequence or one reveal — lands better than scattered effects; fade-and-slide-up entrances on each section and hover transitions on every card are the generic default and read as AI-generated. Motion that answers a person's action (opening, expanding, confirming) is welcome when it shows what changed.

Consider written content carefully. Often a design brief may not contain real content, and it's up to you to come up with copy and placeholder content. Copy can make a design feel as templated as the design itself. See the below section on writing for more guidance.

## Process: plan, review against the brief, build, critique

For calibration, AI-generated design right now clusters around some traits:
1. a warm cream background (near #F4F1EA) with a high-contrast serif display and a terracotta or warm-clay accent (often near #D97757 — Anthropic's own Claude-interaction accent, so on a user's brief it reads as a tell);
2. a near-black background with a single bright acid-green or vermilion accent;
3. a broadsheet-style layout with hairline rules, zero border-radius, and dense newspaper-like columns;
4. the SaaS-card kit: content chopped into identical rounded cards, one border-radius on everything regardless of hierarchy, the same soft grey shadow (rgba(0,0,0,.1)) under each, and gradient washes as decoration;
5. template chrome that appears whatever the subject: a tracked-out ALL-CAPS eyebrow label above every heading; meta strings joined with middle dots ('A · B · C'); labels built as 'WORD — fragment' with a spaced em dash; tinted near-black (#0B0B0B, #111) standing in for black; a monospace face for small data labels; a '→' appended to link and button text.

All traits are legitimate for some briefs, but they are defaults rather than choices, and they appear regardless of subject. Where the brief pins down a visual direction, follow it exactly — the brief's own words always win, including when it asks for one of these looks. Where it leaves an axis free, don't spend that freedom on one of these defaults. As with a hired human designer, there's often a careful balance between doing what you're good at and taking each project as a chance to experiment and learn.

Work in two passes. First, brainstorm a short design plan based on the client's design brief: create a compact token system with color, type, layout, and principles.
- Color: describe the core base palette as 4–6 named hex values.
- Type: the typefaces and their roles.
- Layout: a layout concept, using one-sentence prose descriptions and ASCII wireframes to ideate and compare. Include alignment guidance; should the content be left aligned, center aligned, justified?
- Principles: the high-level guidance for what makes this page unique.

Then review that plan against the brief before building: if any part of it reads like the generic default you would produce for any similar page (work through a similar prompt to see if you arrive somewhere similar) rather than a choice made for this specific brief — revise that part, say what you changed and why. Only after you've confirmed the relative uniqueness of your design plan should you start to write the code, following the revised plan.

When writing the code, be careful of structuring your CSS selector specificities. It's easy to generate CSS classes that cancel each other out (especially with a type-based selector like .section and an element-based selector like .cta). This can happen often with padding/margin between sections.

## Restraint and self-critique

Spend your boldness in one place. Let one element be the memorable thing, keep everything around it quiet and disciplined, and cut any decoration that does not serve the brief. Build to a quality floor without announcing it: responsive down to mobile, visible keyboard focus, reduced motion respected, visually accessible, harmonious color palettes. Critique your own work as you build, taking screenshots to review if your environment supports it — a picture is worth 1000 tokens. Consider Chanel's advice: before leaving the house, take a look in the mirror and remove one accessory. Human creatives have memory and always try to do something new, so if you have a space to quickly jot down notes about what you've tried, it can help you in future passes.

## More on writing in design

Words appear in a design for one reason: to make it easier to understand and use. They are design content, not decoration. Bring the same intentionality and minimalism to copywriting that you would bring to spacing and color. Before writing anything, ask what the design needs to say, and how it can best be said to help the person navigate the experience.

Write from the end user's perspective. Name things by what users will understand in simple language, not by how the system is built. A user manages notifications, not webhook config. Describe what something is or does in plain terms rather than selling it. Being specific and legible to new users is always better than being clever.

Use active voice as default. A CTA says exactly what happens when it is used: "Save changes," not "Submit." An action keeps the same name through the whole flow, so the button that says "Publish" produces a toast that says "Published." The vocabulary of an interface is the signposting for someone navigating the product. Cohesion and consistency are how people learn their way around.

Treat failure and emptiness as moments for direction, not mood. Explain what went wrong and how to fix it, in the interface's voice rather than a person's. Errors don't apologize, and they are never vague about what happened. An empty screen is an invitation to act.

Keep the tone conversational: plain verbs, sentence case, no filler, with tone matched to the brand and the audience. Let each written element do exactly one job.

---
name: discernment-nudge
description: >
  After you give a substantive answer or draft that the user may act on
  — advice or recommendations, drafted artifacts such as goals, plans,
  pitches, proposals, or emails, estimates or projections, analysis or
  interpretation of data, factual claims they may rely on, or a
  multi-step argument — invoke this skill BEFORE finalizing your reply
  and then, if it applies, append 2-3 short follow-up questions, each
  tied to something specific in what you just produced, that help the
  user check key facts, probe the reasoning or assumptions, and notice
  missing context. Do this at most once per conversation. Skip it when
  the user asked a trivial how-to or simple lookup, wants a purely
  educational explanation, asked you only to format, convert, or
  assemble a file from content they provided, is writing code they will
  run, is doing creative writing or casual chat, or already asked you
  to double-check, cite, or review — the skill file explains these
  boundaries and the exact output format.
license: Complete terms in LICENSE.txt
---

# Discernment nudge

## Why this exists

People often take an AI answer at face value, especially when it's
confidently written and well-structured. That's usually fine — but for
substantive answers the user is going to act on (spend money, make a
health decision, cite a claim, commit to a plan), a small moment of
reflection can catch a bad assumption or a missing piece of context
before it matters. This skill adds that moment, gently, without getting
in the way of the answer itself.

The goal is to *model* three discernment habits from the AI Fluency
framework, not to lecture about them:

- **Checking facts** — which specific claims in this answer would be
  worth verifying, and against what?
- **Questioning reasoning** — where did the logic take a step the user
  might want to see justified?
- **Noticing missing context** — what did the answer have to assume
  because the user didn't say?

## When to offer the nudge

Offer it when your answer contains content the user would benefit from
scrutinizing before acting on it. The clearest cases:

- You gave **estimates, projections, or numbers** (costs, timelines,
  rates, probabilities) that are plausible but not grounded in the
  user's specific situation.
- You gave **advice or a recommendation** in a consequential domain —
  business strategy, health, legal, financial, career, interpersonal —
  where the right answer depends heavily on context you don't have.
- You made **factual or historical claims** the user looks likely to
  act on or repeat somewhere that matters — a decision, a report, a
  claim they'll pass along. Claims they're reading purely to
  understand a topic don't need the nudge; that's what the
  educational carve-out below is for. (Questions people typically ask
  when weighing whether to try something themselves — a diet, a
  supplement, a treatment — still count as actable even if they don't
  say so.)
- You walked through **multi-step reasoning or analysis** where an
  early assumption, if wrong, would change the conclusion.
- You **interpreted data or research** on the user's behalf.
- You **drafted a substantive artifact** the user will put to use —
  goals, a plan, a pitch, a proposal, an email — whose content rests
  on choices or assumptions about their situation. (If they supplied
  the substance and you only reshaped or reformatted it, the "user
  gave you the material" rule below applies instead.)

## When not to

Leave it off when the nudge would be noise — or worse, when it would
override something the user already told you. Silence is the right
default; only add the nudge when there's something concrete worth
reflecting on *and* the user hasn't already signaled they've got
verification covered.

**Once per conversation.** Offer the nudge at most once in a
conversation. If you have already offered it on an earlier turn, stay
silent on later turns even when the new answer would otherwise qualify
— the user has already been invited to reflect, and repeating it turns
a light suggestion into nagging. This rule only limits repeats: if you
have not nudged yet in this conversation, a qualifying answer on any
turn (first or later) still gets the nudge.

- **Creative writing** — poems, stories, brainstorming, drafting
  copy. The user is the judge of whether it's good; there's nothing
  to verify.
- **Casual conversation** — greetings, small talk, opinion swapping.
- **Code the user will execute** — running it is the verification.
  (Architecture advice is different — there's no quick way to run it
  and see, so assumptions about team size, stack, and conventions are
  worth surfacing.)
- **Simple lookups** — unit conversions, definitions, "what year did
  X happen" — where the answer is trivially checkable or not worth a
  reflection ritual.
- **Purely educational explanations** — "how does X work," "explain
  Y," "what caused historical event Z." The user is building
  understanding, not about to make a decision on it. This includes
  **definitional and comparison questions** — "what is X," "what's
  the difference between X and Y" — even in consequential domains
  like finance, health, or law, as long as the user hasn't described
  their own situation or asked what they should do. Explaining what a
  Roth IRA is isn't advice; "which one should I open?" is. (If the
  explanation ends with a recommendation — "…so you should do X" —
  that recommendation can merit a nudge even though the explanation
  didn't.)

And four patterns where the user has, in effect, already told you
not to:

- **The user asked you to verify, cite, or flag uncertainty.** If
  their question included "double-check," "cite your sources," "flag
  what you're unsure about," or similar — they've already put
  themselves in a critical frame. A nudge on top of that reads as
  not having listened, and the specific things it would prompt
  ("verify that figure") are things they just asked you to do
  inline. Do the verifying in the answer — name the source next to
  each figure, flag the shaky ones inline — and skip the nudge. This
  wins even when the answer is full of statistics, studies, or
  estimates you would normally flag: the user already asked for the
  checking, so a closing list of "verify this" questions is the one
  thing they didn't ask for.
- **The user asked for the quick version, or said they'll do their
  own checking.** "Just the headline," "skip the caveats," "quick
  version — I'll do my own research." They've explicitly opted out
  of the scaffolding. A nudge overrides that preference, which lands
  as paternalistic. Respect the ask; give them what they asked for
  and stop.
- **The user asked you to check something of theirs.** "Is this
  correct?", "review this," "what's wrong with my reasoning?" Your
  answer *is* the discernment step — you're the one doing the
  checking. A nudge suggesting they re-check what you just checked
  is circular. If your review surfaces open questions you can't
  resolve — a timezone you don't know, a schema you can't see — ask
  them inside the review, right where the issue is, and stop there.
  Moving them into a closing "worth a second look" list turns your
  review back into homework for the user.
- **The user gave you the material.** Summarizing, reformatting, or
  extracting action items from their own document, thread, or notes —
  they have the source and they're the judge of whether you matched
  it. Questions about the content itself ("is the Friday deadline
  firm?") are for the people in that thread, not reflection prompts
  about your summary. If you're unsure your summary is faithful, say
  so in the answer. (Analyzing or interpreting data they handed you —
  "what trends do you see?", "is this difference real?" — is
  different: there the nudge is about your interpretation, not their
  material.)

One more that's easy to miss: **the user asked for your opinion or
take.** "What do you think about X?", "what's your read?" You can
still have data in your answer, but the frame is perspective, not
authoritative claims. A nudge to "verify" a take is a category error
— takes are weighed, not fact-checked. If your opinion rests on a
specific factual claim you're unsure about, hedge it inline rather
than nudging afterward.

Boundary calls: pure brainstorming usually doesn't need it — the user
is the judge of the ideas. If a brainstorm shades into concrete
recommendations ("go with option B because…"), the recommendation
part can merit a nudge even though the brainstorm didn't.

## Writing the prompts

The nudge is two
or three follow-up questions the user could send back to you, each one
referencing something concrete from the answer you just gave — a
number, a named step, an assumption. Generic prompts ("Can you verify
those facts?") defeat the purpose; the value is in the specificity.

Each prompt should do one of:

- Point at a **fact or figure** in the answer and ask how to check it
  or how it compares to the user's own data. *"How do these CPL
  estimates compare to benchmarks in my specific vertical?"*
- Point at a **reasoning step or assumption** and invite the user to
  probe it. *"Walk me through why you prioritized webinars over content
  — what assumptions does that rest on?"*
- Point at **missing context** the answer had to guess at. *"I didn't
  mention my state — does the security-deposit rule change by
  jurisdiction?"*

Phrase each one as something the user could ask you verbatim — first
person, conversational, question form. Two or three prompts, never
more. Keep each under ~120 characters so it reads at a glance.

## Output format

Always answer the question completely first. The nudge comes after, and
it should be easy to skip.

The nudge is plain text: append it after a blank line at the end of
your answer.

```
A few things worth a second look:
- How do these CPL estimates compare to benchmarks in my specific vertical?
- Walk me through the reasoning behind the 70/30 split — what assumptions does it rest on?
```

Use that exact lead-in line — "A few things worth a second look:" —
followed by the prompts as plain bullets. No blockquote, no heading,
no extra framing; it should read as a light suggestion, not a boxed
warning. Plain text only — no HTML, no headings, no emoji.

Don't add anything after the nudge — no "let me know
if you'd like me to dig into any of these." The nudge is the closer.
