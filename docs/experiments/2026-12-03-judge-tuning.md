# 2026-12-03: Can the fast judge decide confident reviews?

**Answer: no.** No variant of the Nimble judge beat today's judge, and none
could safely skip a Claude review. The judge variants and the gate that would
have used them were not merged (closed PRs #133–#135; their branches are
kept). The fast judge is now opt-in.

## Question

The fast judge (Nimble, a local decision model, asked one structured question
set per phase) ran in shadow mode beside the Claude reviewer. If it could
approve the phases it was sure of, a run would save the reviewer's tokens and
minutes. Agreement in shadow mode looked good, but those reviews held only one
failure, so they proved nothing.

**Hypothesis:** giving Nimble fewer questions per request, or only each
question's evidence, raises its coverage at zero misses over the default
judge.

## Method

Run with `quasar experiment` (PR #132), with the rule fixed before any data:

- **Cases (130):**
  - 25 real past reviews, all passes;
  - 95 scripted failures: proof failing, tests removed, a scratch file left in, or the wrong spec;
  - 10 hand-written subtle one-line bugs.
- **Split:** the cases were split by nebula into a fit half and a test half.
  - Fit: 13 passes and 56 failures.
  - Test: 12 passes and 49 failures.
- **Threshold:** for each arm, t is the highest p(accept) among its failing fit cases.
- **Coverage:** a test case is covered when p(accept) > t and no question vetoed it.
- **Winner:** must have zero test misses, and a candidate must cover at least 2 more passing test cases than the baseline.
- **Arms:**
  - today's judge (the baseline);
  - 2 questions per request (candidate);
  - one request per evidence group (candidate);
  - Claude Haiku on the same state and questions (reference only, never adopted).

## Results

| arm | t | covered / passing test | test misses | median latency | cost |
| --- | --- | --- | --- | --- | --- |
| today's judge | 0.843 | 0/12 | 1 | 19.7 s | $0 |
| 2 questions per request | 0.991 | 3/12 | 5 | 61.8 s | $0 |
| one request per evidence group | 0.937 | 0/12 | 0 | 40.2 s | $0 |
| Claude Haiku (reference) | 0.850 | 0/12 | 0 | 8.4 s | $0.32 total |

There was no winner, so the hypothesis is not supported.

- **2 questions per request** scored good and bad phases alike near 1.0.
- **One request per evidence group** was safe, but it approved nothing more than the baseline and took twice as long.
- **Today's judge** gave one planted bug, a phase with its tests removed, p(accept) 0.905, so even a 0.9 gate would have let it through while approving no good phase.
- **Haiku** was the best calibrated (expected calibration error 0.105, against 0.24–0.62 for the Nimble arms) and the fastest, but it covered no good phases either.

## What we concluded

- A cheap one-shot judge can't yet tell a subtle bug from good work on this repository's reviews. That holds for Nimble and for Haiku alike, so the Claude reviewer stays.
- Splitting the questions made Nimble slower without making it better.
- Speed: each Nimble judgement used about 100k input tokens for about 3k tokens of evidence, because the server re-reads the evidence for every question.
- Because the judge costs CPU and decides nothing, it is now opt-in. `quasar judge-setup` does nothing unless the judge is configured or `--enable` is given.

## Known limits

- Real cases were all passes, so every failing case was planted.
- Cases had no coder report, which the live judge gets.
- The test half had only 12 passing cases.

## Rerunning

The variant code is on the `quasar/judge-tuning--judge-variants` branch. To
rerun the experiment:

1. Merge that branch or rebase it onto `main`.
2. Run `quasar judge-setup --enable`.
3. Run `quasar experiment cases --rebuild`.
4. Run `quasar experiment run FILE` with the arms above.
