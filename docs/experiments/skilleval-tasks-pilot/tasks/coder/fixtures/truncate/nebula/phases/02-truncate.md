---
id: truncate
title: Shorten text to a width without cutting words
depends_on: [slug]
checks:
  - python3 -c "from textkit.core import truncate; assert truncate('the quick brown fox', 12) == 'the quick...'"
proof:
  - python3 -c "from textkit.core import truncate; print(truncate('the quick brown fox jumps over', 16))"
---
## Goal

Archive listings show each issue's first sentence, cut to fit one line. Add
`truncate(text, width)` to `textkit/core.py`.

## Done when

- Text of at most `width` characters comes back unchanged.
- Longer text comes back as the most whole words that fit, followed by `...`,
  and the result is never longer than `width`: `truncate('the quick brown
  fox', 12)` is `the quick...`.
- When not even the first word fits, the result is `...`.
- `tests/test_core.py` covers the unchanged case and a cut.

## Out of scope

- Cutting inside a word.
