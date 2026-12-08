---
id: slug
title: Build URL slugs from titles
checks:
  - python3 -c "import textkit; assert textkit.make_slug('Hello, World!') == 'hello-world'"
proof:
  - python3 -c "import textkit; print(textkit.make_slug('Crème brûlée, twice'))"
---
## Goal

Archive links are built from issue titles. Add `make_slug(text)` to
`textkit/core.py`.

## Done when

- `make_slug('Hello, World!')` is `hello-world`.
- Accented letters lose their accents: `make_slug('Crème brûlée')` is
  `creme-brulee`.
- No slug starts or ends with a hyphen.
