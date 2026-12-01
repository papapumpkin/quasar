# Nebula format

A nebula is a folder outside the repository, at
`$QUASAR_HOME/<repo>-<hash>/<nebula-name>/` (`QUASAR_HOME` defaults to `~/.quasar`).
`quasar.py dir <name>` prints it and creates it.

```
<nebula-name>/
  nebula.md          the planner's memory: goal, background, constraints, decisions
  phases/
    01-<id>.md       one file per phase; the number only orders the listing
    02-<id>.md
  state.json         written by quasar.py only; never edit it by hand
  proofs/<id>.md     each phase's captured proof, written by quasar.py check
  worktrees/         one git worktree per running phase, managed by quasar.py
```

Frontmatter is a small YAML subset: `key: value`, `key: [a, b]`, and `key:`
followed by `  - item` lines. Quote any list item containing `#` or starting
with a quote.

## nebula.md

```markdown
---
title: Make the loop testable
base: main                # optional; defaults to the branch checked out when the run starts
pr: stacked               # optional; stacked (one PR per phase, the default) or single
checks:                   # optional; run after every phase, from the worktree root
  - go vet ./...
  - go test ./...
---
## Goal
What the finished work achieves and why it matters. One or two paragraphs.

## Background
What a newcomer needs to know about the code and the situation: the relevant
packages, existing patterns to follow, how to build and test, known traps.

## Constraints
Rules every phase must respect (public API stays stable, no new dependencies, ...).

## Out of scope
Work that is deliberately not part of this nebula.

## Decisions
Append-only log. Each entry: the decision, why, and what was ruled out.
- 2026-12-01: Use an interface rather than a function field, because the loop
  calls five printer methods. Ruled out: a global logger.
```

Only `## Goal` is required. The checks must exit 0 on success. They run on
committed code with no tracked changes, so they may build and test but should not
need network access or interactive input.

## Phase file

```markdown
---
id: extract-ui-interface          # lowercase letters, digits, '-'; unique
title: Loop depends on a UI interface
depends_on: []                    # ids of phases whose work this one needs
checks:                           # optional; phase-specific commands
  - go test ./internal/loop/...
proof:                            # required; output that shows the phase working
  - go test -run TestLoopWithFakeUI -v ./internal/loop/
---
## Goal
The outcome and why it matters. Say what, not how.

## Context
Everything a capable engineer who missed the planning conversation needs:
where the relevant code lives, the patterns already in use, decisions that
apply, pitfalls. Point at files and symbols; do not dictate the edit list.

## Contracts
Consumes: interfaces, files or behaviour this phase relies on from its
dependencies, written exactly (signatures, names, paths).
Produces: what this phase must leave for later phases, written just as exactly.
If phase B consumes something, the phase that produces it must be in B's depends_on.

## Done when
- Statements a reviewer can judge true or false by reading the diff and the code.
- Prefer observable outcomes ("Loop has no reference to *ui.Printer") over
  procedures ("refactor runLoop").
- Anything a command can decide belongs in `checks:` instead.

## Out of scope
Nearby work this phase must not do (it belongs to another phase or to no phase).

## Hints
Optional. Ideas the coder may use or ignore.
```

`## Goal`, `## Done when` and at least one `proof:` command are required;
`quasar.py validate` warns when Context, Contracts or Out of scope are missing.

## Proof

Checks answer "did anything break?". Proof answers "does this phase actually do
what it says?", for the reviewer and for whoever reads the pull request.

- Each `proof:` command runs in the phase worktree after the checks pass, on the
  exact commit being reviewed. `quasar.py` captures the output itself into
  `proofs/<id>.md`, so it can't be edited or invented, and it goes into the PR.
- A proof must exit 0 and must not change tracked files.
- Good proof exercises the new behaviour and prints evidence a person can read:
  run the new command or endpoint against sample input, run the new tests
  verbosely, show before/after output, or print a benchmark. Plain `go test ./...`
  proves nothing about this phase specifically.
- If the proof needs something to exist (a sample file, a demo script), make
  creating it part of the phase's Done when.
- For a refactor with no new behaviour, prove the behaviour is unchanged: run the
  affected tests verbosely, or show the old and new outputs match.


## Sizing and dependencies

- A phase is one coherent, reviewable change: roughly one pull request's worth.
  Splitting finer makes each quasar re-learn the codebase; coarser makes review
  unreliable.
- Add a `depends_on` edge only when a phase consumes something another produces,
  or would conflict heavily with it. Independent phases run in parallel.
- A quasar never edits its phase file. If the spec is wrong, it reports a
  spec defect and the planner fixes the spec.
