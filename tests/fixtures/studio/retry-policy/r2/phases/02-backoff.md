---
id: backoff
title: Limit the attempts of one upload
depends_on: [classify]
checks:
  - test "$(sh upload.sh 500 | grep -c '^attempt ')" -eq 3 # quasar-lint: allow short-pattern
proof:
  - sh upload.sh 500
---
## Goal
A failed upload is tried again within the limits in Constraints, then given up.

## Context
The pretend server always answers `<status>`, and any wait it asks for is zero seconds, so the
script never sleeps.

## Contracts
Consumes: the rule `classify.sh` implements.

Produces: `upload.sh <status>`, which runs on its own, prints one line `attempt <n> <status>` per
try and exits 0 whatever the status, because its output says what happened.

## Done when
- An upload is attempted at most three times in total, the first attempt included, for every retried status.
- A status that `classify.sh` answers `stop` for gets one attempt.

## Out of scope
A real server, and what a person does afterwards.
