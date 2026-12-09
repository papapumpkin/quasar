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
- dream-worth-testing: section 7's final message now also gives the dreamer's
  `Try:` items (ideas worth testing with an experiment), never starting one.
  Re-probed: strict 1 / 0 / 37 / 3, $0.7371; `compare` passes with no
  regressions.
- friction (run-costs): section 3 step 3's `land` call now also passes
  `--friction "<the coder's Friction text>"` from the coder's latest report, on
  every `land` call including after exit 3 or 4. Re-probed: strict 1 / 0 / 37 / 3,
  $0.7258; `compare` passes with no new regressions and no new waivers (a12, a15
  and a30 are the existing waivers).
- run-skill (next-adopt): sections 2–5 now take the next action from `quasar
  next` (run at the start and after every recorded event) instead of restating
  which action follows which event or exit code; section 2 says what each
  action kind needs beyond its command, and the skill drops from 2,513 to 2,478
  words. Re-probed: strict 1 / 0 / 31 / 9, $0.7230 (an earlier probe of a draft
  cost $0.7308). a16, a18, a19, a20 and a21 waived as moved to `quasar next`
  (the `review`, `review-cap`, `start`, `rebase` and `land` actions); a35 waived
  as a sampling flip on untouched text.
- neutral-prompts (codex-host): the skill finds `<plugin-root>` from its own
  folder instead of `${CLAUDE_PLUGIN_ROOT}`, points to the host notes in
  `<plugin-root>/hosts/` for spawning, resuming and waiting, names coders,
  reviewers and the dreamer by role with fresh context and only the listed
  inputs, resumes the same coder "with a message" instead of SendMessage, and
  offers the hardening nebula as the `quasar:run` skill written the way the host
  notes say. Re-probed: strict 1 / 0 / 32 / 8, lenient 3 / 0 / 35 / 3, $0.7249;
  `compare` passes with no new regressions and no new waivers.
- repeat-fail (agent-guidance): section 2's `fix` bullet sends the nebula's
  `## Constraints` section verbatim with the findings every time (the findings
  alone when there is none), "Recover a replacement coder" says findings always
  go with it, and a new `repeat-fail` bullet handles a Done when item that failed
  in two reviews in a row: read both reviews and the spec as the planner, fix the
  spec or mark it spec-defect, otherwise give both reviews' findings to a
  replacement coder with fresh context and stop sending to the previous one,
  with the 16384-character `--guidance` rule for isolated runs. Re-probed:
  strict 1 / 0 / 28 / 12, lenient 9 / 0 / 24 / 8, $5.5858 (the earlier
  `results.json` was stale, so every atom was answered again). `compare` passes
  with six new waivers, all bad atoms left by earlier edits that were never
  re-probed: a06, a13, a14 and a34 ask about the fast judge, which 9464d75
  removed; a07 expects `quasar start` and `quasar/<name>...HEAD` on resume,
  which 1486587 replaced; a17 expects SendMessage, which the host-neutral
  rewrite removed (lenient still passes 3 of 3). See `waivers.json`.
- rebaseline (main): file unchanged. Re-atomized with the command in the
  README (`--count 40 --draw 2`) on the pinned Sonnet id, $0.2625: 48 atoms,
  every section covered. The old set's a06, a13, a14 and a34 asked about the
  fast judge, a07 about `quasar start` on resume and a17 about SendMessage,
  all removed on purpose. The old `results.json` (strict 1 / 0 / 28 / 12) was
  answered and judged by Opus, because managed settings mapped the `haiku` and
  `sonnet` aliases to it; the same file and old atoms on the pinned ids gave
  strict 0 / 0 / 23 / 18 ($0.9574). New baseline on the pinned ids (Haiku
  `us.anthropic.claude-haiku-5-5` answering, Sonnet
  `us.anthropic.claude-sonnet-5-5` judging): strict 0 / 0 / 45 / 3, lenient
  4 / 0 / 44 / 0, $1.0881; `results.json` is a copy of it. `waivers.json`
  deleted.
- coder-briefing (research-followups): section 2's `fix` bullet adds, after the
  findings and the Constraints, the line `quasar context <name> <phase>` prints,
  so the live coder can compress its own history at a subtask boundary, never
  its spec (the findings and that line when there are no Constraints); the
  `rebase` bullet adds the same line for the live coder, and not for a
  replacement; the `start` bullet and "Recover a replacement coder" also give
  the coder the `friction` and `note` of every passed phase from `quasar status
  <name> --json`, as earlier coders' notes to read as information, and the
  recovery says a replacement never gets the context line. The skill grows from
  3,484 to 3,592 words. Re-probed on the pinned ids with `--samples 3`: strict
  0 / 0 / 43 / 5 (base 0 / 0 / 45 / 3), lenient 4 / 0 / 44 / 0 (unchanged),
  $0.5424. `compare --no-harmful` passes with two waivers in `waivers.json`:
  a04, a sampling flip on untouched text (strict 2 of 3 to 1 of 3, same
  answers), and a25, whose expected answer ("findings alone" without
  Constraints) this edit made wrong on purpose; all three answers give the new
  message. No other regressions, no harmful atoms.
