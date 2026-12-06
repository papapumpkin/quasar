# 2026-12-06: Fast judge evidence replay results

**Result: inconclusive.** The preregistered replay was rerun on the local endpoint with the fixed scoring. The rerun used per-criterion lost evidence for typed deferrals and veto priority for the baseline. The repository still has no recoverable real failed reviews. Each typed arm scored at most 2 of 10 fit cases and no held-out case. The rule in [fast-judge-evidence.md](fast-judge-evidence.md) needs at least 10 real passes, 10 real failures and 3 nebula groups in each class. Nothing here measures how well the judge finds failures.

## Setup

- Implementation head `d589942`, definition `evals/fast-judge-evidence.json`. Limits unchanged: 120 cases, 480 requests and 5,400 s. The decision rule includes the 2026-12-06 veto clarification. Runs under a new run ID. The first run was at `6aabb63` (pre-fix code).
- The probe found no judge configured and nothing listening on ports 8000 or 11434. `quasar judge-setup --enable` ran under a scratch `QUASAR_HOME` with `QUASAR_JUDGE_URL=http://127.0.0.1:11434`. It started Ollama 0.40.19 through brew services, and its probe passed. After the run, `quasar judge-stop` under the same home stopped only that server.
- Model `nimble`, checkpoint `sha256:13ae0a50…`, the same runtime pin as the first run.
- **Not like for like with production:** the definition gives the baseline `max_chars` 8000. The production judge defaults to 18000, so the baseline here saw less evidence than it would in use.

## Sample and coverage

- Same frozen case set as the first run, reproduced from its snapshot: the same 13 case IDs (13 real passes, 0 real failures, 4 groups), the same split and the same exclusions. Only the run name and the hashes of the two fixed scripts differ.
- Fit has 10 passes from 2 groups and test has 3 passes from 2 groups, in both runs.
- Excluded at import: 93 with no historical spec, 9 with no capture digest, 5 with unreadable history, 1 with a conflicting verdict.
- Ranking-only cohort: 0 cases. Neither typed arm scored a held-out case, so all 3 were excluded and every arm had 0 slots.
- 78 attempts (13 cases × 3 arms × original and reversed options), 0 errors, wall time 6 min 39 s.

## Measurements (aggregate)

| arm | fit (10) | test (3) | fit latency p95 | fit input tokens p50 / p95 |
| --- | --- | --- | --- | --- |
| baseline | 10 scored, 0 vetoed, unfitted | 3 unfitted | 11.2 s | 39,183 / 61,418 (10 sent) |
| typed | 1 scored, 9 deferred | 3 deferred | 7.9 s | 8,024 / 13,476 (4 sent) |
| typed-compact | 2 scored, 8 deferred | 3 deferred | 8.3 s | 11,240 / 14,730 (5 sent) |

**Typed deferrals by reason, 13 real cases, original options.** Counts for the pre-fix run are in brackets.

| arm | oversize | omitted evidence | insufficient evidence | missing evidence | errors | scored |
| --- | --- | --- | --- | --- | --- | --- |
| typed | 9 [9] | 0 [4] | 3 [0] | 0 [0] | 0 [0] | 1 [0] |
| typed-compact | 8 [8] | 2 [5] | 1 [0] | 0 [0] | 0 [0] | 2 [0] |

- **Oversize** (all 3 held-out cases and 6 of 10 fit cases for typed) comes from criteria and question text, not evidence. Proof and diff contributed nothing to these renders. The typed questions restate each criterion with instructions and three option texts, at 4,248–7,541 characters per case. The fixed state header adds 2,359–5,687 more: preface, Goal, numbered Done when, Out of scope and facts. Typed totals were 8,068–13,121 characters against 8,000. Compact totals were 8,250–13,132 estimated tokens (UTF-8 bytes) against 8,192.
- **Omitted evidence** is the any-omission rule's share. The first run's 4 typed and 5 compact deferrals in this class had renders under the limit, so budget did not cause them. With the per-criterion rule, typed has none and compact 2. Those deferrals now name criteria whose only matching receipts were cut.
- **Insufficient evidence** means the model put most weight on that option for some criterion. These are cases the old rule deferred before asking.
- With reversed options, typed scored 2 fit cases and deferred 2 as insufficient; compact was unchanged. Typed risks on scored passes were 0.001–0.031.
- **Token counts.** Both profiles send one `/v1/systemone` request per case, and `ask` records the server's `usage.input_tokens` unchanged. A direct check showed that figure is summed over the questions in the request. The same state with 1, 2 and 4 typed questions reported 767, 1,852 and 4,976 tokens. With 1, 2 and 8 baseline questions it reported 711, 1,615 and 11,493. The baseline asks 11–20 questions per case and typed 2–10, so the columns show work per request, not prompt size. The compact budget uses its own byte estimate, not these counts.
- **Baseline:** no deferrals or vetoes. It omitted proof in 9 of 10 fit cases and diff in all 10, and both in all 3 test cases. On the 3 held-out passes, its raw risk gave Brier 0.379 and log loss 0.962, with no failures to fit against. Reversed options gave 1 of 3 probability flips, 0 action flips, mean absolute risk change 0.114.

## Conclusion against the preregistration

No winner, inconclusive. Reasons: 0 real failures against 10 required and 2 held-out groups against 3; no arm has an eligible fitted comparison, and both typed arms' forced deferrals (9 and 8 of 10 fit cases) exceed the 25% fit budget; neither candidate scored a held-out case. The offline demonstration also reports inconclusive and says nothing about real performance.

## What the evidence supports

- **Prerequisite: per-round proof archiving.** Quasar archives a phase's proof only on check restart, and the next check overwrites the proof of a rejected review. So replay can rarely recover the exact-SHA proof for a failed review. More history alone will not produce real failures. Archiving proof at every review round will.
- **Collect more real labels:** yes, once proofs are archived per round, including independent criterion labels.
- **Fix evidence selection:** yes, for the question template rather than receipt choice. Most deferrals are now oversize before any evidence is included. Criteria appear in both the state and every question, and each question carries full option text.
- **Revise the criteria:** not indicated. No failure was observed and no criterion label was paired.
- **Opt-in shadow use of a candidate:** not supported. Neither candidate scored a held-out case. The judge stays opt-in and advisory, and this phase changes no deployment policy.
