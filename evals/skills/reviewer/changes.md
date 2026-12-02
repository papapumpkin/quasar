# reviewer (`agents/reviewer.md`)

- a01 (redundant both modes), opening paragraph: cut "and that is the point".
  The model already knows why a reviewer starts fresh. The rule (judge only the
  spec against the code) stays.
- a10 (redundant both modes), step 2: cut "A diff alone hides missing call sites
  and broken callers." This is general review knowledge. The instruction to read
  the surrounding code stays.
- a05 (redundant both modes), read the coder's notes as claims, after forming a
  view: kept. Receipts-first review is a quasar rule.
- a06 (redundant both modes), FAIL when the proof's commit isn't HEAD: kept. It
  is a quasar-specific contract.
- a09 (redundant both modes), the exact `git diff`/`git log` commands: kept.
  They are quasar-specific commands.
- No ineffective or harmful atoms. No waivers.
