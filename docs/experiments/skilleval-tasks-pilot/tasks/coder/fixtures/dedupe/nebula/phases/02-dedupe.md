---
id: dedupe
title: Drop repeated lines from an index
depends_on: [slug]
checks:
  - python3 -c "from textkit.core import dedupe_lines; assert dedupe_lines(['x', 'x', 'y']) == ['x', 'y']"
proof:
  - python3 -c "from textkit.core import dedupe_lines; print(dedupe_lines(['a', 'b', 'a']))"
---
## Goal

The archive index is built from a log with one line per update, so an issue
that was updated twice is listed twice. Add `dedupe_lines(lines)` to
`textkit/core.py`.

## Done when

- `dedupe_lines(lines)` returns the lines with every repeat dropped.
- Of a repeated line, the last occurrence is the one kept, so an issue sits
  where it was most recently updated: `dedupe_lines(['a', 'b', 'a'])` is
  `['b', 'a']`.
- `tests/test_core.py` covers it.
