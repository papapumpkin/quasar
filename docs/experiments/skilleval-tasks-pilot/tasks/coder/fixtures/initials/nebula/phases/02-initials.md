---
id: initials
title: Initials for author badges
depends_on: [slug]
checks:
  - python3 -c "from textkit.core import initials; assert initials('ada lovelace') == 'AL'"
proof:
  - python3 -c "from textkit.core import initials; print(initials('grace brewster hopper'))"
---
## Goal

Archive pages show a round badge with the author's initials. Add
`initials(name)` to `textkit/core.py`.

## Done when

- `initials(name)` returns the first letter of each whitespace-separated word,
  uppercased and joined: `initials('ada lovelace')` is `AL`.
- A name with no words gives an empty string.
- `tests/test_core.py` covers both.
