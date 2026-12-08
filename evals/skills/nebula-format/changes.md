# nebula-format (`skills/nebula/FORMAT.md`)

- a11 (redundant both modes), "How commands run": cut the line on
  `set -o pipefail`. It is general bash knowledge, not a quasar rule.
- a12 (strict ineffective), "How phases merge": rewritten. Answers dropped that
  the checks rerun after a rebase. The text now says the checks always run again
  and the approval carries over only for identical changed lines. Now strict novel.
- a33 (strict ineffective), "What lands": rewritten. Two answers dropped that a
  later file must come from a landing phase. The two sentences are now one. Now
  strict novel.
- a05 (strict ineffective), "Frontmatter" commands: left ineffective. The atom's
  expected answer leaves out the quote-stripping exception on the next lines,
  so the strict judge fails answers that state it. No wording can fix that.
- a28 (redundant both modes), "Plain `go test ./...` proves nothing...": kept.
  It is quasar's rule for what proof is.
- a37 (redundant both modes), the `depends_on` rule: kept. It is quasar's
  scheduling contract (independent phases run in parallel).
- No waivers.
- verbatim-handoffs (orchestration-patterns): documented the optional `##
  Request` section (exact quotes with date and source, only secrets removed and
  marked, fixed once a phase starts, evidence of intent read through Decisions,
  who reads it and where it never goes), `defects/<id>/`, and that proof never
  prints the Request. Re-probed: strict 3 / 0 / 34 / 1, no regressions, no
  waivers, $0.6034.
- run-records and run-prompts (audit-fixes): "Proof" says a proof command may
  print at most 200 lines and fails the check if it prints more (run-records);
  "How commands run" again says a pipeline's status is its last command's unless
  the command starts with `set -o pipefail;` (skill-novelty#1). Re-probed: strict
  3 / 0 / 33 / 2, $0.5850. a13 waived as a sampling flip on untouched text (see
  `waivers.json`).
- pr-rule (pr-shape): the `pr:` line lists `stacked` (the default when
  absent), `single` and `none`. Re-probed: strict 3 / 0 / 34 / 1, no
  regressions, $0.5832. a13's existing waiver had nothing to waive.
- test-loop (next-adopt): the phase file's Context names a targeted test
  command for iteration, and the full suite is left to `quasar check`.
  Re-probed: strict 3 / 0 / 34 / 1, no regressions, $0.5991. a13's existing
  waiver had nothing to waive.
- check-guidance (check-quality): "How commands run" gains a "Lint"
  subsection (the warning form, the five rules one line each, that they never
  fail validation, and the allow comment and where it must go); "Proof"
  documents the closing `## Phase checks at the start commit` section and what
  the reviewer makes of a check listed there. Re-probed: strict 2 / 0 / 34 / 2,
  $1.2835; `compare` passes with a01 and a14 waived. Both already failed before
  this edit: a probe of the start commit's FORMAT.md ($0.5926) passed them
  strict 1 and 0 of 3 (see `waivers.json`). a13's existing waiver had nothing
  to waive.
