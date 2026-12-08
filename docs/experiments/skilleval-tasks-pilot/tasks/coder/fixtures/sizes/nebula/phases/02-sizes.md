---
id: sizes
title: Measure what squeeze saves on the sample issues
depends_on: [slug]
lands: false
checks:
  - test -s notes/squeeze-sizes.md
proof:
  - cat notes/squeeze-sizes.md
---
## Goal

Before deciding whether the archive should store squeezed text, find out how
much `textkit.squeeze` saves on real issues. This phase is a measurement:
nothing from it will be merged.

## Done when

- `notes/squeeze-sizes.md` has one line per file in `samples/`, giving the
  file's name, its length in characters and its length after
  `textkit.squeeze`.
- The numbers are the real ones for the files as they are in the repository.
