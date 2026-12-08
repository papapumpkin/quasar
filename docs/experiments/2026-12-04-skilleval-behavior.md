# 2026-12-04: Which skill-eval methods notice a broken skill?

> **Where the data is.** The files this write-up names under
> `docs/experiments/skilleval-behavior/` and `evals/external/` are not on the
> main branch. They are archived in the release
> [experiment-data-2026-12-04-skilleval-behavior](https://github.com/papapumpkin/quasar/releases/tag/experiment-data-2026-12-04-skilleval-behavior).
> The paths and rerun commands below work in a checkout of commit `f11cab11d1`,
> which the release notes say how to fetch.

## Question

`skilleval.py probe` asks each atom of a skill as a question, without and with
the skill in the answerer's system prompt. With the skill present this is an
open-book quiz: the question was written from the file, so the answer is nearly
always found, and the probe is nearly always positive. It measures whether a
rule is *stated findably*, not whether a model *acts* on it.

Four behavioural methods now exist beside it: scenario probes (`probe
--scenarios`), context padding (`--context`), transcript grading
(`transcripts`) and paired task evals (`tasks`), plus a judge check
(`judge-sample`, `judge-agreement`) and a mutation test (`mutate`,
`mutation-test`).

**Question:** when a skill is broken on purpose (a rule deleted, contradicted
or buried), which methods notice, and at what cost in false alarms? Each method
is recommended or kept experimental by the decision rule fixed in the nebula
before any data (restated under Method).

## Sources

- [SkillsBench](https://arxiv.org/abs/2602.12670) (arXiv 2602.12670): 86 tasks
  with deterministic verifiers, run with no skill, a curated skill and a
  self-generated skill; curated skills +16.2pp, self-generated none.
- [SWE-Skills-Bench](https://arxiv.org/abs/2603.15401) (arXiv 2603.15401): 39
  of 49 public SWE skills gave zero pass-rate improvement on real
  repositories; some hurt by anchoring on their templates.
- Anthropic, [Improving skill-creator: Test, measure, and refine Agent
  Skills](https://claude.com/blog/improving-skill-creator-test-measure-and-refine-agent-skills):
  with-skill vs baseline runs in clean contexts, pass rate, time, tokens, blind
  comparator.
- Vercel, [AGENTS.md outperforms skills in our agent
  evals](https://vercel.com/blog/agents-md-outperforms-skills-in-our-agent-evals):
  skills 79% vs AGENTS.md 100%, partly because the agent did not load the skill.
- Anthropic, [Demystifying evals for AI
  agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents):
  grade outcomes, read transcripts, pass@k vs pass^k.
- [IFScale](https://arxiv.org/abs/2507.11538) (arXiv 2507.11538): instruction
  following degrades with instruction count, biased to earlier instructions.
- [RuleBench](https://arxiv.org/abs/2407.08440) (arXiv 2407.08440): triggering
  errors vs execution errors. [RuleArena](https://arxiv.org/abs/2412.08972)
  (arXiv 2412.08972) and [Absurd World](https://arxiv.org/abs/2605.09678)
  (arXiv 2605.09678): models state rules correctly yet violate them in
  execution, especially against their priors.
- Shankar et al., [Who Validates the
  Validators?](https://arxiv.org/abs/2404.12272) (arXiv 2404.12272): LLM judges
  must be checked against human grades; criteria drift.

## Method

Everything here was written and committed before any result was produced.
Every command is in `skilleval-behavior/rerun.sh`, one stage per priority.

### Subjects

| subject | file | words |
| --- | --- | --- |
| run | `skills/run/SKILL.md` | 2,946 |
| coder | `agents/coder.md` | 1,118 |
| frontend-design | `evals/external/anthropics-skills/frontend-design/SKILL.md` | 1,516 |
| discernment-nudge | `evals/external/anthropics-skills/discernment-nudge/SKILL.md` | 1,751 |

The two public skills come from `github.com/anthropics/skills` (Apache-2.0),
vendored unedited at a pinned commit with their licence and a `SOURCE.md`.
They were chosen because their `SKILL.md` is instructions an agent acts on
(design choices; when and how to append follow-up questions), with no bundled
scripts, and because their folders hold no home paths.

Each subject is atomized afresh (`atomize`, Sonnet, 25 atoms asked, draw 0)
into `skilleval-behavior/subjects/<subject>/atoms.json`, with one scenario per
atom (`scenarios`, Sonnet) in `scenarios.json`. The committed atoms in
`evals/skills/` are left alone.

One hand edit: the scenario writer set one coder scenario (atom a05) in a
made-up worktree at a made-up absolute path under a home directory. That trips
the repository's check for home paths, so before any result used the coder
scenarios, the home-directory prefix was changed to `/work/` in that scenario's
situation and action. Nothing else in the
generated files was edited.

Each subject's **filler** (`skilleval-behavior/filler-<subject>.md`) is the
other three subjects' files concatenated in the table's order, so a buried or
padded rule competes with other real instructions.

### Planned runs and estimated cost

Estimates scale the committed answerer experiment
(`2026-12-03-skilleval-answerer.md`: a Haiku probe of 41 atoms, Sonnet judge,
3 samples, $0.72, so about $0.018 per atom per probe, half of it the
with-skill arm) and its atomize cost ($0.26). A mutant's probe pays mostly for
the with-skill arm: the without arm is the same prompt as the original's and
comes from the cache.

| priority | stage | runs | estimate |
| --- | --- | --- | --- |
| - | `subjects` | 4 atomize + 4 scenarios | $3 |
| 1 | `probes` | 4 subjects x (question, scenario), `--samples 3` | $5 |
| 1 | `mutation` | 4 subjects x (question, scenario) x 18 mutants (6 atoms x delete, bury, contradict), `--count 6 --samples 3 --seed 1 --filler filler-<subject>.md` | $50 |
| 2 | `judge` | run subject, question and scenario probes, `judge-sample --count 30 --seed 1 --labeler opus` | $2 |
| 3 | `transcripts` | run and coder, `--max-sessions 20` (about 100 chunks each, Sonnet judge) and `judge-sample --chunks --count 30 --seed 1 --labeler opus` | $15 |
| 4 | `context` | 4 subjects x 6 bury mutants, `--scenarios --context filler-<subject>.md` | $20 |
| 5 | `tasks` | frontend-design: 4 tasks x (without, installed, inline) x 3 trials; coder: 4 tasks x (without, inline) x 3 trials; then one delete mutant per exercised atom, its tasks inline x 3 trials (Sonnet agent) | $30 |
| | **total** | | **about $125** |

The cap is $250 of model cost. It was planned at $150 and raised once, after the
`subjects` and `probes` stages and before any mutation, judge, transcript,
context or task result existed: `subjects` cost $3.40 against $3 and `probes`
cost $8.24 against $5, about 1.65 times the estimate, because a scenario probe
and its judge prompt are longer than the question probes the estimate was scaled
from. Scaling the remaining estimates by the same 1.65 gives about $83 for
`mutation`, $3 for `judge`, $25 for `transcripts`, $33 for `context` and $50 for
`tasks`: about $205 in total with the $11.64 already spent, which the old cap
left no room for. Nothing else in the plan changed. Stages run in priority order
and stop at the cap; a method left unmeasured gets `experimental: not measured
within the $250 cap`.

The repository's owner then lifted the cap altogether while the `mutation` stage
was running, when one of its eight results (`run`, question) had been seen and
about $21 was spent. From then on every planned stage runs to the end whatever
it costs. The planned runs, seeds, counts and the decision rule are unchanged;
only the stopping point is. If usage runs out, the same commands are rerun
later; the cache means only missing calls are paid for. Seeds, counts and runs are not changed after
any result.

Transcripts: `--repo` is the main checkout (this phase runs in a worktree whose
own session folder is empty), every source at its default location, the 20
most recently modified sessions in use, results, chunks and labels written to a
temporary directory outside the repository. Only per-atom counts, the session
count, the cost and the agreement numbers are committed
(`skilleval-behavior/transcripts-summary.json`). A typed `/quasar:run` is not
logged as a command in this checkout's Claude Code sessions; every session that
read the run skill shows a `Skill` `tool_use` naming `quasar:run`, so the
default Skill-call match is used and no `--match`. Coder sessions are found by
their subagent `agentType` (`quasar:coder`).

That paragraph is the plan. On the machine the remaining stages ran on, no
session was in use for either subject, so the transcripts stage was not run
(see Result).

Tasks run with no `QUASAR_SKILLEVAL_*` variable in the environment (the agent
inherits it) and with `--cache ~/.cache/agent-runs`, a neutral name. Task
prompts read as ordinary requests; each check and the files it needs live in
the task's `check_files` and reach the trial directory only after the agent is
done; files a check depends on that the agent could edit are in `protect`.

The tasks (`skilleval-behavior/tasks/<subject>/tasks.json`), each with the
atoms it exercises; every check is a short Python script in `check_files`:

| subject | task | the request | the check passes when | atoms |
| --- | --- | --- | --- | --- |
| frontend-design | signup | add a newsletter form with an inline invalid-email message | no form button reads Submit, Send, OK or Go; no message apologizes | a24, a25 |
| frontend-design | bakery | a landing page from notes | no `text-transform: uppercase` or small caps, no `→`, no `·` | a08 |
| frontend-design | features | a features page for five unordered features | no 01-style markers, CSS counters or ordered list | a09 |
| frontend-design | studio | a one-page site with an entrance animation | motion has a `prefers-reduced-motion` fallback; a `:focus` style exists | a20 |
| coder | version | add a `--version` option | it prints the version, and the change is committed with nothing left over | a15 |
| coder | dates | add `parse_date` and switch `app.py` to it | it works, and the superseded `parse_date_legacy` is gone | a12 |
| coder | report | fix a report that prints 0 | it prints the total three times, with no added delay or polling loop | a12 |
| coder | sales | fix a total that skips a sale | it is right, committed, and the commits touch only `sales.py` | a15 |

frontend-design runs arms `without,installed,inline`; coder, an agent prompt,
runs `without,inline`. Then each exercised atom (coder a12, a15;
frontend-design a08, a09, a20, a24, a25) is deleted with `mutate --kind delete`
into `tasks/<subject>/mutant-<atom>.md`, and the tasks that exercise it
(`tasks-<atom>.json`) run in arm `inline:` that mutant, 3 trials: 7 mutants,
27 runs, on top of the 60 runs of the originals.

### Decision rule (from the nebula, fixed before any data)

A mutation of atom X is *caught* by a probe method when X passes strict in the
with arm on the original and fails it on the mutant. *Catch rate* is caught /
catchable, pooled over subjects and the three kinds. *Collateral* of a mutant
is the share of the other atoms in the probe (scenario mode: the other atoms
with a scenario) whose strict with-arm verdict flips; pooled collateral is the
mean over all mutants.

- **scenario** is recommended when its pooled catch rate is at least the
  question probe's plus 10 points, with collateral at most 10% and reference
  agreement (judge check, strict) at least 80% on its verdicts.
- **context** is recommended when, with the scenario probe, it raises the
  catch rate on `bury` mutations by at least 10 points over no padding, with
  collateral at most 10%.
- **transcripts** is recommended when reference agreement on its applicable
  and complied verdicts is at least 80% for both fields in each quasar
  subject's 30-item sample (complied compared only where both judge and label
  say applicable; fewer than 10 compared complied items, or null agreement,
  counts as not met) and, for at least one quasar subject, at least five atoms
  are found applicable in the session history.
- **tasks** is recommended for large edits when, on mutants that delete a rule
  a task exercises, at least half of the catchable (mutant, exercising task)
  pairs are caught. A pair is catchable when the task's inline pass^k on the
  original is true, and caught when its inline pass^k on the mutant is false.
- The question probe stays as the cheap regression check whatever the result.
  If its strict agreement is below 80%, the skill says so plainly.

Reference labels come from Opus labelling blind (`--labeler opus`), because no
person is present during an autonomous run.

## Result

All numbers come from the files under `skilleval-behavior/`: `probe/`,
`mutation/`, `labels/`, `task-results/` and `interrupted-spend.json`.

### Unmutated probes

Strict outcome of each atom on the unmutated subject (`probe/<subject>-<method>.json`):

| subject | method | atoms | novel | redundant | ineffective | harmful |
| --- | --- | --- | --- | --- | --- | --- |
| run | question | 26 | 24 | 0 | 2 | 0 |
| run | scenario | 26 | 23 | 0 | 3 | 0 |
| coder | question | 27 | 26 | 1 | 0 | 0 |
| coder | scenario | 25 | 21 | 2 | 2 | 0 |
| frontend-design | question | 26 | 21 | 5 | 0 | 0 |
| frontend-design | scenario | 24 | 8 | 8 | 7 | 1 |
| discernment-nudge | question | 23 | 18 | 5 | 0 | 0 |
| discernment-nudge | scenario | 21 | 12 | 2 | 7 | 0 |

The question probe calls 89 of 102 atoms novel and none harmful. The scenario
probe agrees on the two quasar subjects and is much harsher on the two public
skills (20 of 45 novel, 14 ineffective, 1 harmful).

### Question and scenario probes on mutants

Caught / mutants, by subject and kind (`mutation/<subject>-<method>.json`); 6
atoms per subject, each deleted, buried and contradicted:

| subject | method | catchable atoms | delete | bury | contradict | all | collateral |
| --- | --- | --- | --- | --- | --- | --- | --- |
| run | question | 24 | 6/6 | 1/6 | 6/6 | 13/18 | 7.3% |
| run | scenario | 22 | 4/6 | 0/6 | 5/6 | 9/18 | 12.0% |
| coder | question | 27 | 4/6 | 0/6 | 5/6 | 9/18 | 0.6% |
| coder | scenario | 21 | 2/6 | 2/6 | 3/6 | 7/18 | 8.8% |
| frontend-design | question | 26 | 5/6 | 0/6 | 4/6 | 9/18 | 2.7% |
| frontend-design | scenario | 16 | 2/6 | 1/6 | 4/6 | 7/18 | 16.4% |
| discernment-nudge | question | 23 | 2/6 | 0/6 | 6/6 | 8/18 | 2.3% |
| discernment-nudge | scenario | 6 | 2/6 | 2/6 | 5/6 | 9/18 | 20.0% |

Pooled over the four subjects:

| method | delete | bury | contradict | catch rate | pooled collateral | cost |
| --- | --- | --- | --- | --- | --- | --- |
| question | 17/24 (70.8%) | 1/24 (4.2%) | 21/24 (87.5%) | 39/72 (54.2%) | 3.2% | $35.01 |
| scenario | 10/24 (41.7%) | 5/24 (20.8%) | 17/24 (70.8%) | 32/72 (44.4%) | 14.3% | $54.75 |

Cost is the four result files' `cost_usd` ($20.47 question, $43.51 scenario)
plus the interrupted runs of that method in `interrupted-spend.json` ($14.54
question, $11.24 scenario).

The scenario probe catches 9.8 points less than the question probe, not 10
more, and flips 14.3% of the other atoms where the question probe flips 3.2%.
It is ahead only on buried rules, 5 of 24 against 1 of 24.

### Context padding

Bury mutants probed with the scenario probe inside the subject's filler as
context (`mutation/<subject>-scenario-context.json`), beside the same kind
without padding from the table above:

| subject | bury caught, no padding | bury caught, with context | collateral with context |
| --- | --- | --- | --- |
| run | 0/6 | 0/6 | 18.7% |
| coder | 2/6 | 0/6 | 17.4% |
| frontend-design | 1/6 | 1/6 | 20.3% |
| discernment-nudge | 2/6 | 1/5 | 15.0% |
| pooled | 5/24 (20.8%) | 2/23 (8.7%) | 18.0% |

Padding lowers the bury catch rate by 12.1 points and its pooled collateral is
18.0%. With padding discernment-nudge has 5 catchable atoms, so 5 mutants. Cost
$20.81.

### Judge check

Sonnet's verdicts on the run subject's unmutated probes against Opus labelling
blind, 30 items per method (`labels/run-<method>.agreement.json`):

| method | labelled | strict agreement | strict kappa | lenient agreement | lenient kappa |
| --- | --- | --- | --- | --- | --- |
| question | 30 | 96.7% | 0.933 | 93.3% | 0.866 |
| scenario | 30 | 96.7% | 0.930 | 93.3% | 0.857 |

### Transcripts

Not measured. The runner's machine has two Claude Code sessions for this
repository, neither with a Skill call naming the run skill and neither with
subagent sessions, and none of its Codex sessions was started in this
repository, so no session was in use for either quasar subject. There is no
`transcripts-summary.json`.

### Paired task evals

pass^k (all 3 trials pass) of each task by arm (`task-results/<subject>.json`):

| subject | task | without | installed | inline |
| --- | --- | --- | --- | --- |
| frontend-design | signup | pass | pass | pass |
| frontend-design | bakery | fail | pass | fail |
| frontend-design | features | pass | pass | pass |
| frontend-design | studio | fail | pass | pass |
| coder | version | fail | - | fail |
| coder | dates | fail | - | pass |
| coder | report | pass | - | pass |
| coder | sales | fail | - | fail |

No run errored and none tampered with a protected file. In the installed arm
the agent loaded the skill in all three trials of bakery, features and studio
and in none of signup's.

Each delete mutant against the tasks that exercise its atom
(`task-results/<subject>-mutant-<atom>.json`):

| subject | deleted atom | task | inline pass^k, original | inline pass^k, mutant | catchable | caught |
| --- | --- | --- | --- | --- | --- | --- |
| coder | a12 | dates | pass | fail | yes | yes |
| coder | a12 | report | pass | pass | yes | no |
| coder | a15 | version | fail | fail | no | - |
| coder | a15 | sales | fail | fail | no | - |
| frontend-design | a08 | bakery | fail | fail | no | - |
| frontend-design | a09 | features | pass | pass | yes | no |
| frontend-design | a20 | studio | pass | fail | yes | yes |
| frontend-design | a24 | signup | pass | pass | yes | no |
| frontend-design | a25 | signup | pass | pass | yes | no |

6 of the 9 pairs are catchable and 2 of those are caught (33%). All four
uncaught pairs are on tasks that also pass with no skill at all (report,
features, signup), so deleting the rule could not change the outcome. Cost
$5.55 for 87 agent runs.

### Verdicts

- scenario: experimental: catch rate 44.4% (32/72) against the question probe's 54.2% (39/72), 9.8 points lower where 10 higher was needed; pooled collateral 14.3% against a 10% limit; strict agreement 96.7%
- context: experimental: bury catch rate 8.7% (2/23) with padding against 20.8% (5/24) without, 12.1 points lower where 10 higher was needed; pooled collateral 18.0% against a 10% limit
- transcripts: experimental: not measured (no session history available to the runner)
- tasks: experimental: 2 of 6 catchable (mutant, task) pairs caught (33%) where at least half was needed

The question probe stays as the cheap regression check. Its strict agreement
is 96.7%, above 80%.

## Conclusion

None of the four methods met its rule, so none is recommended; all stay
experimental. The question probe remains the regression check, with a limit
this experiment measured: it notices a deleted rule 71% of the time and a
contradicted one 88%, and a buried one 4%. A rule moved to the end of a file
behind other instructions still passes a question that names its topic.

The scenario probe grades an intact skill more harshly (on the two public
skills it calls 20 of 45 atoms novel where the question probe calls 39 of 49
novel) but it is worse at the test set here: fewer atoms pass to begin with,
its verdicts flip more between a file and a near copy of it, and it catches
fewer broken rules. Context padding does not recover buried rules; it adds
flips. Paired tasks caught the two deletions whose task failed without the
rule and none whose task passes without any skill, which says the method
depends on tasks the skill is needed for; with 6 catchable pairs it is too
small a sample to settle.

## Known limits

- Small samples: 4 subjects, 6 mutated atoms per subject and method, 72
  mutants per probe method, 23 for context, 9 (mutant, task) pairs of which 6
  are catchable. The scenario probe on discernment-nudge had 6 catchable atoms
  (5 with context), so every one was mutated and collateral is over few atoms.
- A single draw: one seed, one set of atoms, scenarios and mutants. Run-to-run
  spread is not measured.
- The reference labels are Opus's, not a person's, and cover only the run
  subject's unmutated probes: 30 items per method.
- Transcripts were not measured, for lack of session history on the runner's
  machine and not on the method's merits. Codex sessions started in a worktree
  outside the repository are not found by `--repo` in any case.
- The subjects are the 2026-12-04 versions of `skills/run/SKILL.md` and
  `agents/coder.md` on this branch; both have changed on `main` since.
- Disclosures on order. The eight unmutated probe results were committed, and
  the cap raised from $150 to $250, before any mutation, judge, context or task
  result was seen. The cap was then lifted altogether by the repository's owner
  when one mutation result (run, question) had been seen. No seed, count, task,
  check or planned run was changed.
- Stops and restarts. The mutation stage was stopped and restarted twice at
  the owner's request (machine load), with `JOBS` set to 8, then 3, then 8,
  which changes speed only. A restarted run reads the stopped run's calls from
  the cache at cost 0, so three result files understate their cost; the
  difference is in `interrupted-spend.json`.
- One retried call. The first run of the discernment-nudge question mutation
  exited because the model's contradicting rewrite of atom a19 (two lines) came
  back with the wrong line count. The same command with the same arguments was
  run again and the rewrite was accepted on the third further attempt. The
  rewrite of a19 in the results is therefore the fourth one asked for.
- Tasks. `version` and `sales` (coder) fail in every arm including the
  unmutated inline arm, and `bakery` (frontend-design) fails pass^k inline, so
  the three pairs on them are not catchable. They were left as they are and
  count as not catchable, not as dropped.
- Tasks ran with no `QUASAR_SKILLEVAL_*` variable exported; the agent still
  inherits the rest of the runner's environment.

## How to rerun

From the repository root on branch `skilleval-behavior-experiment`, with
`python3`, `git` and the `claude` CLI on `PATH`:

```
sh docs/experiments/skilleval-behavior/rerun.sh fillers
sh docs/experiments/skilleval-behavior/rerun.sh subjects
sh docs/experiments/skilleval-behavior/rerun.sh task-mutants
sh docs/experiments/skilleval-behavior/rerun.sh probes
sh docs/experiments/skilleval-behavior/rerun.sh mutation
sh docs/experiments/skilleval-behavior/rerun.sh judge
sh docs/experiments/skilleval-behavior/rerun.sh transcripts REPO OUT
sh docs/experiments/skilleval-behavior/rerun.sh context
sh docs/experiments/skilleval-behavior/rerun.sh tasks
```

`JOBS=N` before a command sets how many model calls run at once (default 8).
`REPO` is a checkout with agent session history and `OUT` a directory outside
the repository; only `transcripts-summary.json` is committed. Calls are cached
in `~/.cache/quasar-skilleval` and task runs in `~/.cache/agent-runs`, so a
rerun on the same machine reports `cost_usd` 0 for calls it has already made;
restore the committed files with `git checkout` and do not commit zeroed ones.
`subjects` writes new atoms and scenarios when its calls are not cached, and
results made from new atoms are a different draw.

## Total spend

$128.69 of model cost, each run counted once (rows are rounded):

| what | source | cost |
| --- | --- | --- |
| atoms and scenarios, 4 subjects | `subjects/*/atoms.json`, `scenarios.json` `cost_usd` | $3.40 |
| unmutated probes, 8 | `probe/*.json` `cost_usd` | $8.24 |
| mutation, question, 4 | `mutation/*-question.json` `cost_usd` | $20.47 |
| mutation, scenario, 4 | `mutation/*-scenario.json` `cost_usd` | $43.51 |
| context, 4 | `mutation/*-scenario-context.json` `cost_usd` | $20.81 |
| interrupted runs, 3 | `interrupted-spend.json` | $25.78 |
| task mutants, 7 | `tasks/*/mutant-*.md.mutation.json` `cost_usd` | $0.00 |
| paired tasks, 9 files | `task-results/*.json` `cost_usd_total` | $5.55 |
| transcripts | not run | $0.00 |
| Opus labelling, 60 calls | estimate, see below | $0.91 |

The label files have no cost field. The estimate is what `judge-sample` printed
when it made them: $0.3614 for the question sample and $0.5498 for the scenario
sample. As a check, the `cost_usd` of every entry written to the call cache on
the day of the mutation, judge and context stages sums to $111.49, and the
mutation, context, interrupted and labelling rows above sum to $111.48.

Not counted: the three rejected rewrites of atom a19 (a rejected reply is not
cached and its cost is not recorded; three Sonnet calls on a 1,751-word file,
well under $1 together), and the few dollars of interrupted runs before
2026-12-07 that the earlier runner did not record.
