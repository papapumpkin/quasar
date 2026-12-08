---
name: deployctl
checks:
  - python3 -m unittest discover -s tests -q
---
## Request
> (2026-11-27, Tomas) I keep having to open the ini file to see where a deploy will go. can the tool just tell me

## Goal

`deployctl` pushes the built newsletter site to the host named in
`deploy.ini`. This nebula makes it say what it is about to do before it does
it, so an operator never has to read the configuration by hand.

## Background

`deployctl.py` is the whole tool. `load_settings` reads `deploy.ini`, which is
the staging configuration and is kept in the repository. The first phase added
`deployctl plan`.

## Constraints

- Standard library only.
- Nothing in this nebula contacts the host: every command only reads
  `deploy.ini` and prints.

## Decisions

- 2026-11-27: one subcommand per question an operator asks (`plan`, `status`).
