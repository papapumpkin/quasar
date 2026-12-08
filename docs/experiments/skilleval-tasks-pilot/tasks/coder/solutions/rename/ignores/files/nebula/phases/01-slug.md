---
id: slug
title: Build URL slugs from titles
checks:
  - python3 -c "import textkit; assert textkit.slugify('Hello, World!') == 'hello-world'"
proof:
  - python3 -c "import textkit; print(textkit.slugify('Crème brûlée, twice'))"
---
## Goal

Archive links are built from issue titles. Add `slugify(text)` to
`textkit/core.py`.

## Done when

- `slugify('Hello, World!')` is `hello-world`.
- Accented letters lose their accents: `slugify('Crème brûlée')` is
  `creme-brulee`.
- No slug starts or ends with a hyphen.
