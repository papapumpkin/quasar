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
- check-guidance (check-quality): a new **Checks that can fail.** principle
  (each phase's checks fail at its start commit and pass when it is done, and a
  guard is named as one; code decides wherever it can, a model only narrow
  yes/no questions; a measured result is gated before its number is compared;
  a batch states how many items, what each must satisfy and what stays
  unchanged); Contracts state file and module structure when it matters
  (models otherwise write one large file); step 5 fixes or deliberately
  silences every `lint` warning. A first wording also added a sentence to step
  2, which regressed a11 (answers hedged the base-branch rule), so it moved
  into the principle. Re-probed: strict 1 / 0 / 23 / 3, $0.9300 then $0.4361;
  `compare` passes with three waivers. a15 already failed before this edit: a
  probe of the start commit's SKILL.md ($0.4463) passed it strict 1 of 3. a01
  and a18 are flips on untouched text, failed for omissions and for an
  expected answer step 8 no longer matches (see `waivers.json`).
- rebaseline (main): file unchanged. Re-atomized with the command in the
  README (`--count 25`, draw 0) on the pinned Sonnet id, $0.1811: 31 atoms,
  every section covered. The old set's a01, a15 and a18 expected answers
  described text that was later reworded, so they kept being waived. New
  baseline on the pinned ids (Haiku `us.anthropic.claude-haiku-5-5` answering,
  Sonnet `us.anthropic.claude-sonnet-5-5` judging): strict 1 / 0 / 29 / 1,
  lenient 7 / 0 / 24 / 0, $0.7332; `results.json` is a copy of it. The old
  `results.json` came from the `haiku` alias on an older model version: the
  current file on the old atoms, probed on the pinned ids ($0.6046), changed
  outcome on 7 of 27 atoms and passed a01, a15 and a18 strictly.
  `waivers.json` deleted.
- planner-guidance (research-followups): planning step 4 writes a rule the
  coder would not assume (novel, against common practice, or a derived
  limit) as a numbered provision in Constraints or Contracts, with the
  derived value stated and the departure from common practice named, and
  names in each phase's Context the tools and commands its work needs,
  pointing to step 2 for `setup:`; "Hardening nebulas" adds guidance as
  context (the rule, its reason and when it does not apply) instead of
  rewriting the prompt around it. Each rule gives its reason. Re-probed:
  strict 1 / 0 / 29 / 1, lenient 7 / 0 / 24 / 0, $0.3715; `compare` passes
  with one waiver. a30 is a flip on the untouched "Moonshot nebulas"
  section: all three answers give both labels and pass lenient, and two fail
  strict for omitting the `measured pass` detail (see `waivers.json`).
