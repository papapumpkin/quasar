# run (`skills/run/SKILL.md`)

- File unchanged. `results.json` comes from the cache and matches the baseline.
- a27 (redundant both modes), the fallback when `gh` cannot open pull requests
  (push the branches, then give the branch names and PR bodies): kept. It is a
  quasar-specific step at the end of a run.
- No ineffective or harmful atoms. No waivers.
- verbatim-handoffs (orchestration-patterns): the SPEC-DEFECT handler writes the
  coder's full report to `/tmp/quasar-<name>-<phase>-defect.md` and passes it to
  `set ... spec-defect --report`. Re-probed: strict 1 / 0 / 38 / 2, $0.7132. a12
  and a15 regressed on untouched text and are waived as sampling flips (see
  `waivers.json`). A second wording ("As with a review, write ...") was probed
  once for $0.7062 and did worse (a02, a12, a15, a40), so the first wording
  stays.
- run-prompts (audit-fixes): the reviewer gets the notes file's path instead of
  the notes text (review-ratchet#11); a spec fixed at the review cap is followed
  by `quasar start` and the same coder (leaner-quasar#4); notes, reviews, defect
  reports and PR bodies go in the nebula's `<scratch>` directory and are deleted
  at named moments, only the judge-setup log stays in `/tmp` (human-layer#5);
  section 7 no longer says the pull requests are already open. Re-probed: strict
  1 / 0 / 34 / 6, $0.7206. a11, a12 and a15 waived as expected answers changed on
  purpose; a02, a26 and a40 waived as sampling flips on untouched text (see
  `waivers.json`).
- pr-rule (pr-shape): section 6 names `stack`'s `nebula_branch`, gains a
  `none` branch (push nothing, open no PR, final message names the kept nebula
  branch as a later `base:` or for the user to merge), and says a mid-run
  request for another shape is applied as the nebula skill says. Re-probed:
  strict 1 / 0 / 36 / 4, $0.7224. a30 waived as a sampling flip on untouched
  text (see `waivers.json`).
- none-hardening (pr-shape): section 7 step 3 bases a hardening nebula after a
  `none` run on the nebula branch with `pr: none`, step 4 tells the user it runs
  as is instead of asking them to merge PRs, and section 6's push fallback says
  it is not for `none`. Re-probed: strict 1 / 0 / 35 / 5, $0.7305. a40's waiver
  reworded, since its step is no longer untouched.
- judge-gate (judge-tuning): section 3 step 1 runs `quasar judge-gate` once per
  READY report; with `gate: off` (the default) the flow is unchanged, with
  `gate: on` the judge runs first and a `gate: pass` line means
  `review --by-judge` and land, anything else the reviewer. The re-review paths
  start at step 1, `--report` is required on every `review` call but
  `--by-judge`, shadow mode is worded as the gate-off case, and section 5 says
  the gate never replaces the final review. Re-probed: strict 1 / 0 / 36 / 4,
  $0.7524. a13 waived as its expected answer ("not at all") changed on purpose
  (see `waivers.json`).
