# Fast judge evidence replay

The replay compares the existing judge, typed criteria with a comparable character budget, and typed criteria with compact evidence. It measures shadow triage against recorded reviewer verdicts. The full reviewer and Quasar checks retain authority.

## Build and freeze a local replay

Use the current checkout's script from the repository that owns the review history. Build cases again when historical inputs change. Use the offline demonstration below to verify the workflow without an endpoint.

```sh
python3 scripts/quasar.py experiment cases --kind judge-replay
cp evals/fast-judge-evidence.json /tmp/quasar-fast-judge-local.json
```

`--kind judge-replay` builds only the replay cases and leaves the other kinds' cases and skip counts alone. Add `--rebuild` to replace the built replay cases from the current histories. A rebuild keeps every case an existing run uses, so earlier runs still report. The printed `kept_referenced` counts those kept cases.

Probe the endpoint before starting anything. If no server answers, set one up in a scratch judge home. `--home` keeps `judge.json` and the server's files there, so the setup never switches on the user's own judge. Only `judge-setup` and `judge-stop` take the scratch home. Building cases, running and reporting use the normal Quasar home and reach the server through the definition's `endpoint`. Stop the server with the same `--home` after the run. `judge-stop` stops only a server that this setup started.

```sh
python3 scripts/quasar.py judge-setup --enable --home /tmp/quasar-judge-scratch
# run and report the experiment
python3 scripts/quasar.py judge-stop --home /tmp/quasar-judge-scratch
```

Setup writes the default local Ollama URL, `http://127.0.0.1:11434`, into the scratch `judge.json`; set the definition's `endpoint` to it. `QUASAR_JUDGE_URL` isn't needed. If it is set, it applies only to the `judge-setup --home` command, and the definition's `endpoint` must name the same server.

Edit the temporary definition before running. Set a unique `name`, the loopback endpoint, the model identifier the server reports, and a `runtime` identifier containing the serving build and model checkpoint digests. Keep that server and checkpoint in place across the run and any resume. The local serving protocol returns a model identifier. The operator supplies the server and checkpoint pin. Set `max_cases`, `max_requests`, `wall_seconds`, and `timeout` for the available budget. The case limit samples whole nebula groups in a deterministic hash order. The wall clock starts with the first reserved attempt and includes pauses across invocations. The runner reserves one request per attempt before calling the worker, so interruption consumes a slot. The definition and snapshot are stored before the first request, so an interrupted first run can be reported. A record torn by interruption is discarded on resume or report. It resumes with the remaining attempts and reports unfinished cases as deferrals.

```sh
python3 scripts/quasar.py experiment run /tmp/quasar-fast-judge-local.json
python3 scripts/quasar.py experiment report fast-judge-evidence
```

Use the value of `name` in the report command. Run the same command to resume. The local run directory contains a snapshot of case contents, input hashes, implementation hashes, limits, arm configuration, and fit/test IDs. `run` and its resume refuse any change in the definition, implementation, case set, or exclusion counts; that requires a new run name. A report of a finished run checks only that the cases its snapshot sampled are still stored unchanged, so building new cases later doesn't break it. The report emits aggregate counts and metrics. `report.md` is a short Markdown summary, and `report.json` beside it in the run directory holds the full result. Keep the definition used for the live run, histories, snapshots, and result logs local.

## Import independent archives

The builder joins numbered reviews to ledger verdicts, checks the phase's latest preceding check and start, and reconstructs the diff from the historical integration head. It compares retained ledger events with state counts and landing order. It accepts proof bytes only when the commit header and a recorded capture-time digest both match. Older archived proofs may lack that digest. The builder reports exclusions for those captures. Older scratch reports are mutable, so imported ledger cases carry missing notes.

A local archive with an independently retained capture receipt can be added through the same registry.

```sh
python3 scripts/quasar.py experiment add-case /tmp/quasar-archive-case.json
```

Use the standard case envelope with a unique `id`, `kind` set to `judge-replay`, the original nebula name as `group`, `source` set to `real`, `label` set to `pass` or `fail`, and `defect` set to null. Set `data` as follows.

| Field | Contents |
| --- | --- |
| `phase`, `sha` | Original phase ID and full reviewed commit |
| `phase_file` | Object containing the parsed phase `body` and boolean `lands` |
| `proof`, `diff`, `facts` | Exact captured proof, phase diff from the merge-base with the comparison head, and the corresponding facts from `judge.phase_facts` |
| `notes` | Exact-commit coder report if retained, otherwise null |
| `provenance` | Object with `kind: "archive"`, the historical comparison head as `base`, ISO UTC `reviewed_at`, `checked_sha`, `reviewed_sha`, `verdict`, `review_receipt`, the capture-time `proof_hash` and its `capture_source`, and matching `spec_hash`, `nebula_hash`, `phase_spec`, `nebula_spec` |
| `criterion_labels` | Independent labels keyed by `done_1`, `done_2`, and so on, using `satisfied`, `violated`, or `insufficient_evidence`. Omit unlabelled criteria. |
| `variants` | Optional `paraphrase` with replacement Done when text, and `flip-fact` with an object containing hypothetical `proof` and `diff` |

Prepare one archive per exact commit. The review and capture references identify independently retained records. Copy their digests from those records. For each criterion, examine the frozen commit and receipts before seeing judge output. Record insufficient evidence when the evidence leaves the criterion unresolved. Add a paraphrase only if the criterion requirements are equivalent. A fact-flip variant changes a relevant receipt while preserving the case pairing. These variants are secondary and keep the original case's group. Choice-option reversal requires no archive field.

## Read the comparison

The primary cohort keeps the earliest eligible rejected commit and the latest eligible passed commit per phase. Conflicting exact-SHA verdicts are excluded. Later groups go to test, with every revision and variant staying in its nebula group. The fit policy uses at most one review per four cases, including forced deferrals and baseline vetoes. Each vetoed baseline row is a routed review, as the current judge fails a vetoed phase. If forced deferrals plus vetoes exceed that ceiling, the arm is ineligible. Score ties receive the same action. Selection uses fit recall, then fit p95 latency, then profile name.

The held-out ranking-only comparison gives each arm the same floor-of-one-quarter number of slots among cases scored by all three arms. Vetoed baseline rows take the top slots, then risk orders the rest. Case IDs break score ties. Typed arms have no vetoes. The report includes excluded counts, observed test action coverage and failure shares, and a paired percentile interval from 2,000 nebula-group bootstrap samples. A supported result requires at least 10 passes and 10 failures and 3 groups in each class in both held-out cohorts, at least two extra ranked failures caught with a positive lower interval bound, no extra misses at the fitted cutoff, no extra errors or deferrals, and a candidate latency p95 at most 1.5 times baseline. Synthetic data have their own summary.

Temperature calibration fits the shared reviewer failure target on fit and compares Brier score, log loss and five equal-width reliability bins on held-out scored real cases. Isotonic is evaluated with at least 20 scored fit examples per label, five distinct risks and scored cases from at least five fit groups. Monotone calibration preserves ordering apart from possible ties and cannot improve ranking on its own. The typed criterion summary separately gives label and score coverage and evaluates one-vs-rest probabilities when at least 20 paired labels span at least two outcomes.

The report gives observed token and latency p50/p95, including failures where observable. Baseline and typed have the same character limit and account for question overhead according to their templates. Compact uses the judge's UTF-8-byte token estimate when a tokenizer is unavailable. Omission counts and budget units travel with each arm. Missing scores and unattempted cases stay in the deployed denominator. Notes, provenance and diff-length slices give context for incomplete evidence.

## Offline demonstration

```sh
python3 tests/test_judge_replay.py --proof
```

This runs a deterministic fixture through the experiment registry, checks pairing, grouping, resume and variants, and prints aggregate counts. The decision is inconclusive because it uses no real held-out reviews.
