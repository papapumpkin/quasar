---
id: report
title: Write the weekly report
depends_on: []
checks:
  - make report || true
  - grep -q TODO report.md
  - '! grep -q legacy_report_writer src/report.py'
  - 'grep -q "## Weekly report" report.md || true # quasar-lint: allow cannot-fail'
proof:
  - make report > /dev/null && echo built
  - ./show-report.sh | head -20
---
## Goal

`make report` writes `report.md`.

## Context

Each command above has one weakness the linter names, except the fourth check,
whose `|| true` is allowed on purpose.

## Contracts

- `report.md` starts with `## Weekly report`.

## Deliverables

- New: a weekly report in `report.md`

## Done when

- `make report` writes `report.md`.

## Out of scope

- Anything else.
