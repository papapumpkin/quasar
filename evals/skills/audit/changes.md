# audit (`skills/audit/SKILL.md`)

- audit-skill: baseline taken when the skill was added; no edits since. Strict
  0 / 0 / 25 / 0, lenient 2 / 0 / 23 / 0: every atom is novel strictly, and
  nothing is harmful or ineffective, so nothing to trim or rewrite yet.
- neutral-prompts (codex-host): the skill finds `<plugin-root>` from its own
  folder instead of `${CLAUDE_PLUGIN_ROOT}`, points to the host notes in
  `<plugin-root>/hosts/` for spawning and resuming, spawns `auditor` and
  `verifier` agents by role with fresh context, and offers the `quasar:nebula`
  skill instead of `/quasar:nebula`. First `results.json`. Re-probed: strict 0 /
  0 / 24 / 1, lenient 2 / 0 / 22 / 1, $0.4081. a20 waived as a sampling flip on
  untouched text (see `waivers.json`).
