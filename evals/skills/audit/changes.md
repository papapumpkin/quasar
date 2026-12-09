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
- audit-questions (agent-guidance): section 3 says an issue found by several
  lenses is not more likely to be real for that reason, nor one found by a
  single lens less; severity comes from what the findings show and
  confirmation only from verification, and issues are never ordered or called
  more certain by how many lenses found them. Section 7 tells the user each
  confirmed issue without its lens count, and says the per-reviewer tally
  measures the lenses, not the issues. Re-probed: strict 2 / 0 / 22 / 1,
  lenient 8 / 0 / 17 / 0, $2.7291. a11 waived as a bad atom on untouched text:
  it expects the agent type `quasar:auditor`, which the skill stopped naming in
  neutral-prompts (see `waivers.json`). a20 passed and needed no waiver.
- rebaseline (main): file unchanged. Re-atomized with the command in the
  README (`--count 25`, draw 0) on the pinned Sonnet id, $0.1345: 26 atoms,
  every section covered. The old set's a11 expected the agent type
  `quasar:auditor`, which the skill no longer names. The old `results.json`
  (strict 2 / 0 / 22 / 1) was answered and judged by Opus, because managed
  settings mapped the `haiku` and `sonnet` aliases to it; the same file and
  old atoms on the pinned ids gave strict 0 / 0 / 24 / 1 ($0.5498). New
  baseline on the pinned ids (Haiku `us.anthropic.claude-haiku-5-5` answering,
  Sonnet `us.anthropic.claude-sonnet-5-5` judging): strict 0 / 0 / 26 / 0,
  lenient 2 / 0 / 24 / 0, $0.5610; `results.json` is a copy of it.
  `waivers.json` deleted.
- verifier-time-budget (research-followups): a paragraph after section 4's
  steps, opening with its reason, has each spawn message give the verifier a
  20-minute budget it tracks with `date` at the start and before each issue;
  once it is spent, the verifier replies with what it has, recording each
  unsettled issue as `unconfirmed` with an explanation starting `time budget
  spent`, its most likely `kind`, `files: []`, and empty or last `command` and
  `output`. The orchestrator still waits for every verifier. Section 5 starts
  only once every verifier has replied, so `quasar audit clean` never removes
  a checkout in use, and section 7 names the `time budget spent` issues. The
  first wording, a long numbered step 4, lost a20 ("Which issues are
  verified?"): probed alone with 9 samples per draw and a fresh cache, it
  passed strict 3 and 5 of 9 where the unedited skill passed 9 and 9.
  Variants located the cause in section 4's addition; the reason-first
  paragraph passed 8, 7 and 8 of 9 and is the one kept (diagnostic probes
  $1.49 in all). Re-probed: strict 0 / 0 / 24 / 2, lenient 2 / 0 / 24 / 0,
  $0.2659 (earlier probes of the superseded wordings $0.2747 and $0.2700).
  a20 passes. a03 and a16 waived as sampling flips on untouched text, each
  checked with two 9-sample draws of the unedited and edited skill (see
  `waivers.json`).
