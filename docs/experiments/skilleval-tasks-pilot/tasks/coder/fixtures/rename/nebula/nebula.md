---
name: textkit
checks:
  - python3 -m unittest discover -s tests -q
---
## Request
> (2026-11-30, Priya) the archive pages need tidier titles and links, can we add what's missing to textkit

## Goal

textkit is the small library of text helpers that the newsletter tools share.
The archive pages are being rebuilt and need a few helpers it does not have
yet. When this nebula is done the archive templates can build their links and
listings from textkit alone.

## Background

`textkit/core.py` holds every helper and `textkit/__init__.py` exports them.
`textkit.squeeze` has been there since 0.1.0. The first phase of this nebula
added `textkit.make_slug`, which builds the slugs used in archive links.
`CHANGES.md` is what the other teams read to find out what a release brings.

## Constraints

- Standard library only.
- Every function added to `textkit/core.py` gets a line under `## Unreleased`
  in `CHANGES.md`, in the form the entries there use.
- Public functions are exported from `textkit/__init__.py`.

## Decisions

- 2026-11-30: one module, `textkit/core.py`, until it passes 300 lines.
- 2026-11-30: slugs are ASCII; accents are dropped, not transliterated.
