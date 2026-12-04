# 2026-12-03: Can `quasar next` pick the scheduler's next action?

**Answer: yes, by the rule set before the run.** On 169 replayed decision
points, `quasar next` matched every label (169/169). Opus reading the run skill
matched 166/169. The script was never wrong on a case Opus got right, so the
rule says adopt it. Adopting it, by shrinking the run skill to "run
`quasar next` and do what it says", is a separate change.

## Question

The run skill is the scheduler's instructions. Each run, the session model
re-reads them and works out from memory what to do next. That decision depends
only on the nebula's recorded state, so `quasar next <name>` can make it
deterministically. Does the script decide as well as the model does?

**Hypothesis:** quasar next picks the scheduler's next action at least as
accurately as Opus reading the run skill, and is never wrong where Opus is
right.

## Decision rule

Quoted from the nebula's Decisions, written before any data:

> Recommend adopting `quasar next` if, over all cases (nothing is fitted, so
> the train/test split would only throw evidence away; the test-split numbers
> are reported too), both hold:
>
> 1. the script is never wrong on a case where the Claude arm is right;
> 2. the script's accuracy is at least the Claude arm's.
>
> Otherwise, don't adopt it. The write-up says which cases broke the rule. A
> case whose recorded label is itself wrong (the scheduler erred) is listed
> and excluded from both arms by hand, with the reason. It is never silently
> dropped.

## Method

The run used `quasar experiment` with case kind `next` and the `accuracy`
scorer. The experiment file is
[quasar-next-replay.json](quasar-next-replay.json).

**Cases (169).** Each case gives the phases with their dependencies, the
ledger up to a decision point, and a focus phase (or `-`, the nebula as a
whole). The label is the action due now for that focus.

- **Real (149):** cut from the ledgers of the seven nebulas that have one.
  These are audit-fixes (43), skill-novelty (39), judge-tuning (21),
  audit-skill (15), pr-shape (13), orchestration-patterns (9) and run-costs (9).
  This nebula's own ledger was excluded (`--exclude quasar-next`) because it
  was still running. run-costs had passed and merged before the cases were
  built, so it is included. Each label is what the scheduler actually did next
  for the focus phase, read from that phase's next ledger event.
- **Scripted (20):** two cases for each rare path, labelled by hand from the
  run skill's rules. The paths are fix, review-cap, cap reset after a spec fix,
  rebase, land after a rebase, needs-review, fix-spec, start after
  `set pending`, blocked, and start after a `passed-no-land` dependency.

| label | real | scripted | total |
| --- | --- | --- | --- |
| land | 36 | 2 | 38 |
| wait | 36 | 0 | 36 |
| review | 32 | 2 | 34 |
| start | 29 | 4 | 33 |
| final-review | 8 | 0 | 8 |
| rebase | 5 | 2 | 7 |
| fix-spec | 2 | 2 | 4 |
| fix | 0 | 4 | 4 |
| blocked | 1 | 2 | 3 |
| review-cap | 0 | 2 | 2 |

**Skipped points (19).** These are decision points whose next ledger event
maps to no single action. Each reason gives the focus phase's event, then its
next event:

| reason | count |
| --- | --- |
| start then start (a resumed session restarting a phase) | 6 |
| check ok then check ok | 4 |
| review pass then check ok | 3 |
| check failed then start | 2 |
| check ok then land needs-review | 1 |
| check ok then set spec-defect | 1 |
| review fail then start (a spec fix after a failed review) | 1 |
| start then set spec-defect | 1 |

**Arms:**

- `opus-run-skill` (the baseline) is the general `claude` arm with model
  `opus`. Its system prompt is the whole `skills/run/SKILL.md` as merged on
  `main`, and it gives one sample per case. It is asked the case's prompt and
  answers `{"label": ...}`.
- `script` (the candidate) is the `next` arm. It runs `scheduler.next_actions`
  on the case's phases and events and answers the focus phase's action.

**Split:** the scorer splits cases by group: each nebula is one group, and so
is each scripted case. The test half holds 83 cases.

## Result

| arm | correct / all cases | correct / test split | errors | median latency | cost of the first run |
| --- | --- | --- | --- | --- | --- |
| opus-run-skill | 166/169 (98.2%) | 81/83 (97.6%) | 0 | 2.8 s | $2.79 |
| script | 169/169 (100%) | 83/83 (100%) | 0 | 0 s | $0.00 |

- `worse_than_baseline` for `script` (wrong where Opus is right): **none**.
- `better_than_baseline` for `script` (right where Opus is wrong): 3 cases.

These are every case where the arms disagree or either is wrong, taken from
the run's `results.jsonl`:

| case | label | opus-run-skill | script |
| --- | --- | --- | --- |
| next-audit-fixes-judge-setup-79 | land | review | land |
| next-audit-fixes-learning-tools-76 | land | review | land |
| next-scripted-cap-reset-1 | fix | review-cap | fix |

- **The two audit-fixes cases** both follow the same pattern. A review passed,
  then the coder checked a new commit with no `land behind` in between. The run
  skill says to retry `land` there (land exit 1: the coder runs check, then
  retry), and `land` decides for itself whether the new sha needs a review. The
  scheduler did land both, and both landed. Opus asked for a new review.
- **The cap-reset case** has four failed reviews, then a spec fix (`start` with
  a new spec hash), then one more failure, at round 5. `quasar review` counts
  failures since the last spec change (`fails_since_start`), so this is
  1 of 5: the findings go back to the coder. Opus read the round number and
  stopped reviewing.

The first, uncached run cost $2.79 for 169 Opus calls (about $0.017 each),
well under the $15 budget. A rerun hits the skill-eval cache and reports $0.

**Labels checked for errors.** Every real case whose label is not the plain
next step was read against the run skill and `quasar.py`. That means each
land after a re-check, each rebase, review after `needs-review`, fix-spec,
blocked, start after `set pending`, and a second final review after a
final-review spec fix. No recorded label was found wrong, so none was
excluded. The three cases Opus missed were also read: each label matches what
the run skill and `quasar.py` say.

## Conclusion

**Adopt `quasar next`.** Both conditions of the rule hold over all cases:

1. The script is wrong on no case where Opus is right (`worse_than_baseline`
   is empty).
2. The script's accuracy, 169/169, is at least Opus's 166/169.

No label was found wrong, so the verdict with the wrong labels excluded is the
same: adopt. The test-split numbers agree (83/83 against 81/83). The report's
"Winner: script" line agrees too, but it didn't decide this: the rule did.

Opus's three misses were on the run skill's least-written paths: a `land`
retried after a re-check, and the review cap's reset after a spec fix. These
are the steps a model has to reconstruct from scattered sentences, and the
script encodes them once.

## Known limits

- **The real labels mostly mirror the script's rules.** They come from
  `next-cases` label rules that read the ledger the same way `scheduler.py`
  does. The script agreeing with them shows consistency more than
  independent correctness. The hardest points are the 19 skipped ones (see
  Method), where the next event maps to no single action. Neither arm was
  tested on those.
- **Rare paths are thin.** Real ledgers hold almost only the happy path:
  `fix` and `review-cap` appear only in scripted cases, and `blocked` and
  `fix-spec` mostly so. The scripted cases are labelled by hand from the run
  skill, two per path.
- **One sample per case.** Opus answered each case once, so its 3 misses may
  vary between runs.
- **Opus saw a summary, not the session.** It answered from the ledger lines
  in the prompt, not from a live session with agent reports. A live scheduler
  also sees its coder's messages, which can make some decisions easier.
- **The cap reset follows the spec hash only.** `quasar start` also resets
  the failure count when `nebula.md` changes, which the ledger doesn't record.
  Neither the labels nor the script see that.
- **`--rebuild` rebuilt the `review` cases too.** `experiment cases --rebuild`
  replaces every built case, not only the `next` ones. Re-reporting the
  earlier judge-tuning run now reads the rebuilt review cases.

## How to rerun

From the root of this repository, with `claude` logged in:

```bash
quasar.py experiment cases --rebuild --exclude quasar-next
quasar.py experiment run docs/experiments/quasar-next-replay.json
quasar.py experiment report quasar-next-replay
```

`run` resumes: it skips (case, arm) pairs that already have a result. A
renamed experiment starts a new run, but Opus answers still come from the
skill-eval cache. To ask Opus afresh, point `QUASAR_SKILLEVAL_CACHE` at an
empty folder. To include this nebula's own decisions, drop
`--exclude quasar-next` once it has finished.
