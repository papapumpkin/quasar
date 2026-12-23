---
id: classify
title: Tell passing failures from lasting ones
depends_on: []
checks:
  - test "$(sh classify.sh 500)" = retry && test "$(sh classify.sh 404)" = stop
proof:
  - sh classify.sh 500 && sh classify.sh 404
---
## Goal
One script decides whether a failed upload is worth another attempt.

## Context
The Constraints in nebula.md say which responses are tried again. A 5xx response is a passing
failure.

## Contracts
Produces: `classify.sh <status>`, which prints `retry` or `stop` for a failed upload's HTTP status.

## Done when
- `sh classify.sh <status>` prints `retry` for each status the Constraints allow another attempt
  for, and `stop` for every other one.

## Out of scope
Uploading, and counting attempts.
