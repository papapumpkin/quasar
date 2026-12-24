---
title: Retry failed uploads
pr: none
---
## Goal
An upload that fails for a passing reason is tried again a limited number of times, and a person
is told what to do when the last attempt fails too.

## Constraints
- Make three total attempts, including the first.
- Retry HTTP 429 using Retry-After. Stop on every other 4xx response.
- Use only `sh` and the usual text tools.

## Decisions
- 2026-12-01: The limits on trying again are in Constraints only, so there is one place to change
  them.
- 2026-12-01: `upload.sh` pretends to upload. Its server always gives the same answer, so every
  run prints the same lines.
