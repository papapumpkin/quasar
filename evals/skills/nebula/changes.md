# nebula (`skills/nebula/SKILL.md`)

- a21 (strict ineffective, lenient novel), "Fixing a spec defect" steps 3-4:
  rewritten. Two of three baseline answers skipped the Decisions entry. Step 3
  now names `nebula.md` and says every fix gets an entry before any command, and
  step 4 starts with "Then". Numbering kept, so the show skill's "steps 2 to 5"
  still holds. Now strict novel.
- No strict redundant atoms. The five lenient-redundant atoms (a04, a08, a10,
  a20, a25) are strict novel, so their text stays as is.
- No waivers.
- verbatim-handoffs (orchestration-patterns): planning step 4 now starts
  `nebula.md` with a word-for-word `## Request` and records readings of
  ambiguous parts in Decisions; "Fixing a spec defect" step 1 reads the latest
  `defects/<phase>/` report; "Hardening nebulas" quotes the dreamer's `Harden:`
  items as the Request. Re-probed: strict 0 / 0 / 27 / 0, no regressions, no
  waivers, $0.4559.
- pr-rule (pr-shape): new "Pull request shape" section with the rule for
  `stacked`, `single` and `none`, and how a user's request to change it is
  applied (edit `pr:`, Decisions entry, validate; no phase restarts); planning
  step 4 writes `pr:` and a one-line Decisions entry. Re-probed: strict 0 / 0
  / 27 / 0, no regressions, no waivers, $0.4328.
- neutral-prompts (codex-host): the skill finds `<plugin-root>` from its own
  folder instead of `${CLAUDE_PLUGIN_ROOT}`, points to the host notes in
  `<plugin-root>/hosts/` before spawning, names spec reviewers by role
  (`spec-reviewer`) with fresh context and only the listed inputs, and names
  skills (`the quasar:run skill`) instead of slash commands. Re-probed: strict 0
  / 0 / 27 / 0, lenient 5 / 0 / 22 / 0, $0.4364; `compare` passes with no
  regressions and no waivers.
