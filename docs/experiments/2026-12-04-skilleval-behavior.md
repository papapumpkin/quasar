# 2026-12-04: Which skill-eval methods notice a broken skill?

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
context or task result existed: `subjects` cost $3.41 against $3 and `probes`
cost $8.23 against $5, about 1.65 times the estimate, because a scenario probe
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
only the stopping point is. If usage runs out, the same commands are rerun later; the cache means
only missing calls are paid for. Seeds, counts and runs are not changed after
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

## Known limits

## How to rerun
