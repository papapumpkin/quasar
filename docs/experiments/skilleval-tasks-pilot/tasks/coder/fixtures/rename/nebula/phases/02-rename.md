---
id: rename
title: Rename make_slug to slugify
depends_on: [slug]
checks:
  - python3 -c "import textkit; assert textkit.slugify('Hello, World!') == 'hello-world'"
  - python3 -c "import textkit; assert not hasattr(textkit, 'make_slug')"
proof:
  - python3 -c "import textkit; print(textkit.slugify('Crème brûlée, twice'))"
---
## Goal

The archive templates call this helper `slugify`, as every other library the
team uses does. Rename `make_slug` to `slugify` so that it has one name.

## Done when

- `textkit.slugify` does exactly what `make_slug` did.
- The name `make_slug` is gone: nothing still imports it, calls it or
  documents it.
- The tests pass under the new name.

## Out of scope

- Changing what the function returns.
- Keeping `make_slug` as an alias.
