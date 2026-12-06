# 2026-12-06: Fast judge evidence replay results

**Result: inconclusive.** The preregistered replay ran on a local endpoint. The repository has no recoverable real failed reviews, and neither typed arm scored a case. The rule in [fast-judge-evidence.md](fast-judge-evidence.md) needs at least 10 real passes and 10 real failures from at least 3 nebula groups in each class. Nothing here measures how well the judge finds failures.

## Setup

- Implementation head `6aabb63`, definition `evals/fast-judge-evidence.json`, with the 120-case, 480-request and 5,400 s limits unchanged. Endpoint `http://127.0.0.1:11434`.
- Probe: no judge was configured and nothing answered on ports 8000 or 11434. `nimble:latest` was already pulled. Running `quasar judge-setup` with a separate `QUASAR_HOME` and `QUASAR_JUDGE_URL` started Ollama 0.40.19 through brew services. The probe passed with P(yes) 0.000. `quasar judge-stop` then stopped the server that setup had started.
- Model `nimble`, checkpoint `sha256:13ae0a50…` (9.0B, qwen3_5, mxfp8, MLX runner). This digest is pinned as `runtime` in the local definition.
- Reproduce with `experiment cases`, `experiment run <local definition>` and `experiment report <name>`. The definition, snapshot and journal stay local.

## Sample and coverage

- Built replay cases: 13 real passes, 0 real failures, from 4 nebula groups. Synthetic cases: none.
- Excluded at import: 93 with no historical spec, 9 with no capture digest, 5 with unreadable history, and 1 with a conflicting verdict at the same SHA.
- Split by group: fit has 10 passes from 2 groups and test has 3 passes from 2 groups.
- Ranking-only cohort: 0 cases. The typed arms scored no held-out case, so all 3 were excluded and every arm had 0 slots.
- Requests: 78 attempts, 13 cases × 3 arms × 2 variants (original and reversed options). Wall time was 6 min 43 s. There were no paraphrase or fact-flip variants, because no case carries them.

## Measurements (aggregate)

| arm | fit actions (10) | test actions (3) | errors | test latency p50 / p95 | fit input tokens p50 / p95 |
| --- | --- | --- | --- | --- | --- |
| baseline | 10 unfitted | 3 unfitted | 0 | 10.0 s / 10.2 s | 39,183 / 61,418 |
| typed | 10 deferred | 3 deferred | 0 | 0.001 s / 0.001 s | 8,024 / 13,476 (4 sent) |
| typed-compact | 10 deferred | 3 deferred | 0 | 0.005 s / 0.005 s | 11,240 / 14,730 (5 sent) |

- **Recall, uncertainty, false flags and clears:** none can be computed. With no real failures there is no fitted cutoff or recall, and the paired 95% bootstrap interval is null. With no cutoff, no case was flagged or cleared.
- **Deferrals:**
  - Typed arms: every case was deferred as oversize (typed 9, compact 8) or for omitted evidence (typed 4, compact 5). Every typed request omitted proof and diff text. Even after those omissions, 9 typed renders were still 8,068–13,121 characters against the 8,000 limit. So the criteria and question text alone exceeded the limit.
  - Baseline: no deferrals, but it omitted proof in 9 of 10 fit cases and diff in all 10.
- **Calibration:** the baseline's raw risk on the 3 held-out passes was 0.567 (2 cases) and 0.693 (1 case), with 0 failures observed. Brier score 0.375, log loss 0.952. Temperature and isotonic fits were not possible because fit has one label class.
- **Wording:**
  - Baseline, reversed options on test: 2 of 3 probability flips and 0 action flips. The mean absolute risk change was 0.111.
  - Typed arms: abstained on both orderings, so there are no scored pairs.
- **Length:** every held-out case was in the long-diff slice and lacked notes. The criterion-label summary expected 19 labels, but 0 were paired and none were independently labelled.

## Conclusion against the preregistration

No winner and no measured improvement. The result is inconclusive for three reasons:

1. There are 0 real failures, against 10 required, and only 2 held-out groups, against 3.
2. No arm has an eligible fitted comparison.
3. Both candidates have no scored evidence.

Neither candidate could be selected on fit. The offline demonstration (`python3 tests/test_judge_replay.py --proof`) checks how the replay runs using fixture data. It also reports inconclusive and says nothing about real judge performance.

## What the evidence supports

- **Collect more real labels:** yes, first. The replay cannot test anything until it has real rejected snapshots with retained spec, proof digest and criterion labels. Archive imports through `experiment add-case` are the documented route.
- **Fix evidence selection:** yes. Under the shared 8k budget the typed profiles defer every real case, because their fixed criteria and question text uses up the budget before any evidence is included. A candidate must fit at least one piece of evidence per criterion before a rerun means anything.
- **Revise the criteria:** not indicated. No failures were observed and no criterion was scored.
- **Try a candidate in opt-in shadow mode:** not supported. Neither candidate produced a single real score. The judge stays opt-in and advisory, and this phase does not change deployment policy.
