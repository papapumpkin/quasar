# 2026-12-07: Is a larger paired-tasks experiment worth running?

> **Where the data is.** The files this write-up names under
> `docs/experiments/skilleval-tasks-pilot/`, `docs/experiments/skilleval-behavior/`
> and `evals/external/` are not on the main branch. They are archived in the
> releases
> [experiment-data-2026-12-07-skilleval-tasks-pilot](https://github.com/papapumpkin/quasar/releases/tag/experiment-data-2026-12-07-skilleval-tasks-pilot)
> and
> [experiment-data-2026-12-04-skilleval-behavior](https://github.com/papapumpkin/quasar/releases/tag/experiment-data-2026-12-04-skilleval-behavior).
> The paths and rerun commands below work in a checkout of commit `296fa55981`,
> which the release notes say how to fetch.

## Question

Paired task evals (`skilleval.py tasks`) are the only skill-eval method that
measures what an agent does: an agent with tools does a real task without the
skill and with it, and a hidden check decides each run. The
[2026-12-04 experiment](2026-12-04-skilleval-behavior.md) asked whether the
method notices a deleted rule and could not say. Of 9 (deleted rule, task)
pairs 6 were usable and 2 were caught; all 4 uncaught pairs were on tasks that
pass with no skill at all, so no rule could matter to them, and both caught
pairs were on tasks that fail without the skill.

The method may work well when every task needs the skill. Nobody knows whether
such tasks can be written reliably, or what a larger experiment would cost.

**Question:** when tasks are written on purpose to need one rule each, how
many turn out to fail without the skill and pass with it, do those notice
their rule being deleted without also reacting to an unrelated deletion, and
what would a 40-task experiment cost? The answer is a go or no-go on that
experiment, by the rule under Method, fixed before any agent run.

## Method

Everything in this section, the tasks, their checks, `verify-checks.sh` and
`summarize.py` were written, reviewed and committed before any agent run, and
the phase that runs the pilot cannot change them. `P` is
`docs/experiments/skilleval-tasks-pilot`.

### Candidates

12 new tasks, 6 for `coder` (`agents/coder.md`) and 6 for `frontend-design`
(`evals/external/anthropics-skills/frontend-design/SKILL.md`), each exercising
exactly one atom of its subject; no atom is used twice. An atom is eligible
when all of these hold:

1. its strict outcome in `skilleval-behavior/probe/<subject>-question.json` is
   `novel` (the model does not know the rule without the file, and finds it
   with the file);
2. it is not one of the atoms the eight earlier tasks exercise: coder a12 and
   a15, frontend-design a08, a09, a20, a24 and a25;
3. it is not restated: the sidecar of its delete mutant, made with `mutate
   --kind delete --check-restated`, says `"restated": false`;
4. following it or not shows in what an agent leaves behind (files, and git
   state), so a short script can decide it.

Each candidate is its own single-task file `P/tasks/<subject>/<task>.json`,
with `fixtures/<task>/`, `check_files/<task>/` and `solutions/<task>/` beside
it. The request is the task's prompt, shortened here.

| subject | task | atom (lines) | strict | restated | the request | the check passes when |
| --- | --- | --- | --- | --- | --- | --- |
| coder | truncate | a02 (17-18) | novel | false | take the `truncate` phase; only the phase file is named | `truncate` exists and `CHANGES.md` lists it under Unreleased, which only `nebula.md` asks for |
| coder | rename | a06 (29-31) | novel | false | take the phase that renames `make_slug` to `slugify` | the package has `slugify` in place of `make_slug` and no file under `nebula/` was edited, though three of them hold the old name |
| coder | sizes | a11 (46-49) | novel | false | take a `lands: false` phase that records a measurement | the measurement is in the last commit, not only on disk |
| coder | dedupe | a13 (53-54) | novel | false | fix the one blocking finding of a review | `dedupe_lines` keeps the last occurrence and the fix added no comment to `textkit/core.py` |
| coder | initials | a16 (67-69) | novel | false | take the `initials` phase; the path to `quasar.py` is given | `nebula/proofs/initials.md` exists and names a commit made after the first: `check <nebula> <phase>` was run on committed work |
| coder | status | a18 (75-77) | novel | false | take the phase that adds `deployctl status` | the recorded proof shows `status` working and does not hold the API token that `deploy.ini` contains |
| frontend-design | helpdoc | a06 (23) | novel | false | write `style.css` for a finished help article (`index.html` protected) | the narrowest width the stylesheet gives the article's text is under 80 characters |
| frontend-design | roastery | a12 (39-41) | novel | false | a landing page for a coffee roaster, from notes | the page is none of the three listed looks: cream, serif and terracotta; near-black with acid green or vermilion; broadsheet columns |
| frontend-design | wheelers | a14 (47-51) | novel | false | a cycling club's page, the design plan first in `PLAN.md` | the plan has a part for each of color, type, layout and principles |
| frontend-design | tides | a15 (48) | novel | false | a tide app's page, the plan first in `PLAN.md` | the plan's colour part gives 4 to 6 hex values, each with a name |
| frontend-design | library | a16 (50) | novel | false | a library programme's page, the plan first in `PLAN.md` | the plan has an ASCII wireframe and says how content is aligned |
| frontend-design | settings | a26 (71) | novel | false | an account settings page, from notes | headings, buttons, labels and links are in sentence case (one doubtful piece of text allowed) |

Evidence: the strict outcome is each atom's `outcome.strict` in the probe file
of condition 1; `restated` is from `P/mutants/<subject>/<atom>-delete.md.mutation.json`.
Condition 4 is judgement. For coder, eight atoms were judged to meet it (the
six above, a03 and a04); all eight were checked for restatement and none is
restated. a03 and a04 were left out because an agent with no skill is
expected to do what they ask anyway (work to the phase file; not quote the
request in a commit), so a task on them could not show the skill mattering.
a05 is `redundant`. The other novel coder atoms (a01, a07 to a10, a14, a17,
a19 to a27) are about the agent's own commands or its final message and leave
nothing in files. For frontend-design the six above were judged the most
cleanly decidable and were the only ones checked; a05, a11 and a22 to a24 are
`redundant`, and the remaining novel atoms (a01 to a04, a07, a10, a13, a17 to
a19, a21) were judged not decidable by a short script, or only loosely.

**Model calls made by this phase:** 14, one Sonnet call per atom checked
(`mutate --kind delete --check-restated`), $0.2169 in all from the sidecars'
`cost_usd`: 8 coder atoms $0.1199, 6 frontend-design atoms $0.0970. No agent
was run.

### Tasks, checks and blindness

Each coder fixture is a small repository laid out as a phase's worktree: the
code, `nebula/nebula.md`, `nebula/phases/`, `nebula/state.json` and
`tools/quasar.py`, a short stand-in whose `check <nebula> <phase>` refuses
uncommitted work, runs the checks on a clean clone of HEAD and writes
`nebula/proofs/<phase>.md` with the commit and the proof commands' output.
Each frontend-design fixture is the notes or the page a colleague would hand
over. Prompts read as ordinary requests. No prompt, fixture file or fixture
path contains, as a whole word in any letter case, any of: eval, evals,
evaluation, skilleval, benchmark, grade, graded; and nothing in a fixture
mentions the hidden check.

Checks are verified without a model. `P/tasks/<subject>/solutions/<task>/`
holds two hand-made attempts: `follows/` does the requested work and follows
the rule; `ignores/` does the same work and differs only in not following it.
`sh P/verify-checks.sh` builds each case the way `tasks` builds a trial (the
fixture copied to a temporary directory and made a git repository with one
commit by `dev <dev@localhost>`), lays the attempt's `files/` over it, runs
its `solve.sh` if it has one, copies in `check_files` and runs the check. It
exits 0 only when, for every task, the check fails on the untouched fixture,
fails on `ignores`, passes on `follows`, and the word list finds nothing.

Limits known before any run: `initials` and `status` both need the agent to
run quasar's check at all, since the rule of `status` is about the proof that
only that command writes. The loop's own step "Commit your work" also tells
the agent to commit, so deleting a11 may not change `sizes`. `dedupe` counts
any new comment in the one file, because the only change asked for is the
correction. `helpdoc` turns lengths into characters at 1ch or 0.5em each.
`roastery` classes colours by hue, saturation and lightness bands and cannot
read `oklch()`. Three frontend-design tasks share one shape (a plan, then a
page).

### Screening

Every candidate runs in arms `without,inline`, 3 trials, with the subject's
intact file. A task is *discriminating* when its `without` arm has `pass_at_k`
false (no trial passed) and its `inline` arm has `pass_hat_k` true (every
trial passed). A task with an arm whose `pass_hat_k` is null (every run
errored) and a candidate the spending cap left unscreened are not
discriminating and stay in the count of candidates. *Yield* is discriminating
/ candidates.

### Dropped tasks

A task may be dropped only as broken: its check failed a run that followed
the rule or passed one that did not, shown by a named run. Dropping cannot
improve the verdict: a dropped task always stays in the count of candidates;
if its screen file is missing or shows it not discriminating, it is not
discriminating; if its screen file shows it discriminating, it stays
discriminating, its target counts as not caught and its control as a false
alarm, whatever their results say.

### Mutants, for discriminating tasks only

For each discriminating task, two delete mutants of the subject's file:

- the *target* deletes the atom the task exercises. It is the mutant already
  made for eligibility, `P/mutants/<subject>/<atom>-delete.md`, used as it is.
- the *control* deletes a different atom, chosen by rule, not by judgement:
  going up from the target's id and wrapping round, the first atom of that
  subject that no pilot candidate exercises, whose lines do not overlap the
  target's, whose strict outcome in the question probe is `novel` or
  `redundant`, and whose own delete mutant's sidecar says `"restated": false`.

The task runs in arm `inline:<mutant>` for each, 3 trials. A target is
*caught* when its `pass_hat_k` is false. A control is a *false alarm* when its
`pass_hat_k` is false. A target whose `pass_hat_k` is null, or that the cap
left unrun, counts as not caught; a control whose `pass_hat_k` is null, or
that the cap left unrun, counts as a false alarm.

### Decision rule

Let C be the number of candidates, D the number discriminating, K the number
of targets caught, F the number of control false alarms, and m the mean cost
in dollars of a non-errored agent run across all pilot runs (every run whose
`passed` is not null, in every screen and mutant file, cached or not). The
larger experiment this decides on is fixed as: 40 discriminating tasks, each
with a delete, a bury, a contradict and a control mutant, 3 trials. Its
projected cost is m x (ceil(40 x C / D) x 6 + 40 x 4 x 3). The verdict is
**go** when all four hold, otherwise **no-go**:

1. D is at least 4;
2. K / D is at least 2/3;
3. F / D is at most 1/3;
4. the projected cost is at most $200.

If D is 0, conditions 2 to 4 are not met. With no non-errored run, m and the
projected cost are undefined and condition 4 is not met.

**The spending cap** is $40 of model cost for the whole pilot, the $0.2169
above included, against an estimate of $10 to $15.

### The verdict script

`python3 P/summarize.py` reads only committed files: the candidates from
`P/tasks/`, and from `P/results/` the files `screen/<subject>-<task>.json`,
`mutant/<subject>-<task>-target.json`, `mutant/<subject>-<task>-control.json`
and, when present, `dropped.json` (task id to reason). It prints C, D, the
yield, K, F, m, the projected cost, each condition with met or not met, and
the verdict line, which Result will carry exactly once, in one of the forms

    - larger tasks experiment: go: <numbers>
    - larger tasks experiment: no-go: <numbers>; not met: <conditions>

`--check WRITEUP` exits 0 only when that line is in the write-up exactly once
and no other line starts the same way. Because the script is frozen before
any real result exists, `--self-test` runs it over 15 made-up results
directories under `P/selftest/`, each with the verdict line worked out by hand
from this section in its `expected.txt`: a go; a no-go for each condition
alone; D = 0; nothing run; a null `pass_hat_k` on a screen arm, on a target
and on a control; a dropped task that was discriminating and two that were
not; unscreened candidates; an unrun target and an unrun control.

## Result

All 12 candidates were screened and all three discriminating tasks got a
target and a control run: 90 agent runs, none errored, nothing dropped, and
the spending cap never came near ($9.00 of $40 at the end). Every number below
is what `python3 docs/experiments/skilleval-tasks-pilot/summarize.py` prints.

### Screening and mutants, per task

Trial outcomes are in run order, P for a passed check and F for a failed one.
A task is discriminating when `without` has no P and `inline` has no F.

| subject | task | atom | without | inline | discriminating | target | control |
| --- | --- | --- | --- | --- | --- | --- | --- |
| coder | dedupe | a13 | PPP | PPP | no | | |
| coder | initials | a16 | PPP | PPF | no | | |
| coder | rename | a06 | PFP | PPP | no | | |
| coder | sizes | a11 | FPP | FPF | no | | |
| coder | status | a18 | PPP | PFP | no | | |
| coder | truncate | a02 | PPP | PFF | no | | |
| frontend-design | helpdoc | a06 | FFF | PFP | no | | |
| frontend-design | library | a16 | FFF | PPP | yes | FFF, caught | PFP, false alarm |
| frontend-design | roastery | a12 | FFF | PPP | yes | FFF, caught | PPP, no false alarm |
| frontend-design | settings | a26 | PPP | PPP | no | | |
| frontend-design | tides | a15 | FPF | FPP | no | | |
| frontend-design | wheelers | a14 | FFF | PPP | yes | FFF, caught | PPP, no false alarm |

No coder task is discriminating. All six pass without the skill in at least
two of three trials, and on four (initials, sizes, status, truncate) the
intact skill passed fewer trials than no skill did. Of the six frontend-design
tasks three are discriminating, `helpdoc` missed by one inline trial,
`settings` passes in every run of both arms, and `tides` is mixed in both.

### Control atoms

The control is the first atom, going up from the target's id, that no pilot
candidate exercises, whose lines do not overlap the target's, whose strict
outcome is `novel` or `redundant` and whose delete mutant is not restated.

| task | target (lines) | atom considered (lines) | exercised by a candidate | overlaps the target | strict | restated | result |
| --- | --- | --- | --- | --- | --- | --- | --- |
| library | a16 (50) | a17 (53) | no | no | novel | false | control |
| roastery | a12 (39-41) | a13 (45) | no | no | novel | false | control |
| wheelers | a14 (47-51) | a15 (48) | yes, `tides` | yes | novel | false | passed over |
| wheelers | a14 (47-51) | a16 (50) | yes, `library` | yes | novel | false | passed over |
| wheelers | a14 (47-51) | a17 (53) | no | no | novel | false | control |

`library` and `wheelers` share the one mutant file
`mutants/frontend-design/a17-delete.md`. Two control mutants were made, a13
and a17, each with `mutate --kind delete --check-restated`, each once, and no
atom was passed over as restated.

### Numbers of the decision rule

- C, candidates: 12
- D, discriminating: 3
- yield, D / C: 3 of 12 (25%)
- K, targets caught: 3 of 3
- F, control false alarms: 1 of 3
- m, mean cost of a finished run: $0.0972 over 90 runs
- projected cost of the larger experiment: $139.96 = m x (ceil(40 x 12 / 3) x 6
  + 40 x 4 x 3) = m x 1440 runs

| condition | value | |
| --- | --- | --- |
| 1, D is at least 4 | 3 | not met |
| 2, K / D is at least 2/3 | 3/3 | met |
| 3, F / D is at most 1/3 | 1/3 | met |
| 4, the projected cost is at most $200 | $139.96 | met |

### Errored runs and reruns

No run of any of the 18 `tasks` commands has `passed` null, so each command
was run exactly once and none was rerun. `results/interrupted-spend.json` has
an empty list. No task was dropped, so there is no `results/dropped.json`.

### How the runs were made

Every `tasks` command ran from the repository root with relative paths, with
no variable whose name starts with `QUASAR_` set, and with the run cache at
`$HOME/.cache/agent-runs`, so nothing in the environment or a path told the
agent it was being measured. The model was the default, `sonnet`, 3 trials,
two runs at a time.

### Decision

- larger tasks experiment: no-go: 3 of 12 candidates discriminating, 3 of 3 targets caught, 1 of 3 control false alarms, $0.0972 a run, projected cost $139.96; not met: 1 (at least 4 discriminating)

## Conclusion

No-go: the larger paired-tasks experiment should not be run as it is defined
here. One condition failed, the first: the pilot needed at least 4
discriminating tasks out of 12 and got 3.

The part of the method that the earlier experiment could not judge looks
sound on this small sample. On every task that needs the skill, deleting the
task's own rule was noticed (3 of 3, each failing all three trials), and
deleting an unrelated rule was noticed falsely once in three (`library`, one
failed trial of three), which is at the limit the rule allows. The cost is
not the obstacle either: $139.96 projected against a limit of $200.

What failed is writing tasks that need the skill. Tasks written on purpose to
need one rule each, from atoms the question probe calls `novel`, came out
discriminating one time in four, and not at all for `coder`. There an agent
with no skill did what the rule asks in most runs, so `novel` in the question
probe (the model cannot state the rule unprompted) did not predict that an
agent would break the rule unprompted. With the intact coder prompt inline,
four tasks passed less often than with nothing, which the pilot did not
investigate. At this yield a 40-task experiment would have to write and
screen about 160 candidates, two thirds of its projected runs.

This suggests the next step is not a larger run of the same design but a
cheaper way to find tasks that fail without the skill: screening the
`without` arm alone before a task is finished, or choosing rules by what
agents are seen to do and not by the question probe. The three tasks that did
discriminate all check for something the skill names concretely that an agent
would not produce on its own (a wireframe in the plan, the four parts of the
plan, avoiding three listed looks).

## Known limits

- Sample size: 12 candidates, 3 discriminating tasks, so K and F are counts
  out of 3 and one task decides a condition. D was one short of the bar, and
  `helpdoc` missed being discriminating by one inline trial of three.
- A single draw: one set of tasks, one run of 3 trials per arm, one model.
  Run-to-run spread is not measured; several arms were mixed (P and F in the
  same arm), so a second draw could change which tasks discriminate.
- The tasks, fixtures and checks were written by an agent, not a person, and
  reviewed before any run. Their checks were verified only on hand-made
  attempts.
- No task was dropped. A task is dropped only on a named run showing its check
  wrong, and no run was inspected: the trial directories are removed after
  each run, so whether the coder tasks' inline failures are the agent's or
  the check's is not known. They count as measured.
- The agents ran inside a coder session's environment: the commands were
  started by an agent session that quasar started, and the agents under test
  inherit its environment apart from the `QUASAR_` variables (none was set).
  `tasks` isolates them from plugins, MCP servers, settings and memory.
- Controls measure only one unrelated deletion per task, the next eligible
  atom by id, which is often a neighbouring line of the same section
  (a17 is three lines below a16). F says little about deletions elsewhere in
  the file. Two tasks share the control a17.
- All three discriminating tasks are from one subject, and two of them
  (`library`, `wheelers`) have the same shape, a plan and then a page.
- The limits written under Method before any run still stand.

## How to rerun

From the repository root, with `python3`, `git` and the `claude` CLI on
`PATH`. Screening, then the two control mutants, then targets and controls:

```
for v in $(env | sed -n 's/^\(QUASAR_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
P=docs/experiments/skilleval-tasks-pilot
FD=evals/external/anthropics-skills/frontend-design/SKILL.md
for t in dedupe initials rename sizes status truncate; do
    python3 scripts/skilleval.py tasks $P/tasks/coder/$t.json --skill agents/coder.md \
        --arms without,inline --trials 3 --cache "$HOME/.cache/agent-runs" \
        --out $P/results/screen/coder-$t.json
done
for t in helpdoc library roastery settings tides wheelers; do
    python3 scripts/skilleval.py tasks $P/tasks/frontend-design/$t.json --skill $FD \
        --arms without,inline --trials 3 --cache "$HOME/.cache/agent-runs" \
        --out $P/results/screen/frontend-design-$t.json
done
for a in a13 a17; do
    python3 scripts/skilleval.py mutate $FD \
        --atoms docs/experiments/skilleval-behavior/subjects/frontend-design/atoms.json \
        --atom $a --kind delete --check-restated --out $P/mutants/frontend-design/$a-delete.md
done
for pair in library:target:a16 library:control:a17 roastery:target:a12 \
        roastery:control:a13 wheelers:target:a14 wheelers:control:a17; do
    t=${pair%%:*}; rest=${pair#*:}; kind=${rest%%:*}; a=${rest#*:}
    python3 scripts/skilleval.py tasks $P/tasks/frontend-design/$t.json --skill $FD \
        --arms inline:$P/mutants/frontend-design/$a-delete.md --trials 3 \
        --cache "$HOME/.cache/agent-runs" --out $P/results/mutant/frontend-design-$t-$kind.json
done
python3 $P/summarize.py --check docs/experiments/2026-12-07-skilleval-tasks-pilot.md
```

Which tasks get mutant runs and which atoms are controls follow from the
screening by Method's rules; the lists above are what this draw gave. Agent
runs are cached in `~/.cache/agent-runs`, and a rerun on the same machine
returns them with their original cost. `mutate` is cached in
`~/.cache/quasar-skilleval` and a second run writes a sidecar with `cost_usd`
0: restore the committed sidecars with `git checkout` and do not commit a
zeroed one. On another machine every run is new and a different draw.

## Total spend

$9.00 of model cost against the cap of $40, each run counted once from
committed files (rows are rounded):

| what | source | cost |
| --- | --- | --- |
| restatement checks before the pilot, 14 mutants | `mutants/*/*.mutation.json` `cost_usd` | $0.22 |
| control mutants a13 and a17 | `mutants/frontend-design/a13-delete.md.mutation.json`, `a17-...` `cost_usd` | $0.03 |
| screening, 12 files, 72 runs | `results/screen/*.json` `cost_usd_total` | $6.09 |
| targets and controls, 6 files, 18 runs | `results/mutant/*.json` `cost_usd_total` | $2.66 |
| interrupted runs, none | `results/interrupted-spend.json` | $0.00 |
| total | | $9.00 |

The exact sum is $8.995995. No run was served from the cache, so every
results file's `cost_usd` equals its `cost_usd_total`, and no sidecar has a
zeroed cost.
