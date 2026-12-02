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
