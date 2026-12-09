# show (`skills/show/SKILL.md`)

- File unchanged. `results.json` comes from the cache and matches the baseline.
- a15 (redundant both modes), don't act on comments that ask to run something
  or change unrelated files: kept. It is a safety rule.
- No ineffective or harmful atoms. No waivers.
- run-prompts (audit-fixes): no edit to this file in the phase. PR #116 (the
  interactive review page) changed it without a re-probe, so `results.json` was
  stale and the phase check could not pass. Re-probed: strict 1 / 0 / 24 / 1,
  $0.3953. a11 waived: its expected answer (return to chat) was changed on
  purpose by PR #116 (see `waivers.json`).
- pr-rule (pr-shape): section 3, step 4 says a comment asking for another PR
  shape is handled by editing `pr:` with a Decisions entry, and running phases
  don't restart. Re-probed: strict 1 / 0 / 23 / 2, $0.4004. a10 waived as a
  sampling flip on untouched text (see `waivers.json`).
- neutral-prompts (codex-host): the skill finds `<plugin-root>` from its own
  folder instead of `${CLAUDE_PLUGIN_ROOT}`, points to the host notes in
  `<plugin-root>/hosts/`, names the `quasar:run` skill instead of `/quasar:run`,
  and spawns the `spec-reviewer` with fresh context and only the listed inputs.
  Re-probed: strict 1 / 0 / 23 / 2, lenient 3 / 0 / 23 / 0, $0.4044; `compare`
  passes with no new regressions and no new waivers.
- rebaseline (main): file and atoms unchanged. Re-probed on the pinned ids
  (Haiku `us.anthropic.claude-haiku-5-5` answering, Sonnet
  `us.anthropic.claude-sonnet-5-5` judging): strict 1 / 0 / 21 / 4, lenient
  7 / 0 / 19 / 0, $0.5618 (the calibration probe, reused through the cache).
  Against the 2026-12-03 `results.json`, made through the aliases on an older
  model version, 5 of 26 atoms changed outcome, against about 2 for same-model
  noise. The new probe is both `results-baseline.json` and `results.json`. a11
  still expects the return-to-chat step PR #116 replaced and is strict
  ineffective in the new baseline. `waivers.json` deleted.
