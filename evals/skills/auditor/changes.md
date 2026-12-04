# auditor (`agents/auditor.md`)

- audit-skill: baseline taken after the prompt was added (audit-agents); no
  edits since. Strict 7 / 0 / 18 / 0. The seven strictly redundant atoms (a01,
  a07, a08, a10, a14, a16, a23) are general reviewing sense plus the reply's
  copy-unchanged and empty-list rules; kept for now, since the reply format is
  what the audit records check, and trimming waits for evidence from real audits.
- No harmful or ineffective atoms. No waivers.
- neutral-prompts (codex-host): only the frontmatter `description:` changed,
  naming the `quasar:audit` skill instead of `/quasar:audit`. First
  `results.json`. Re-probed: strict 7 / 0 / 18 / 0, lenient 18 / 0 / 7 / 0,
  $0.4336; `compare` passes with no regressions and no waivers.
