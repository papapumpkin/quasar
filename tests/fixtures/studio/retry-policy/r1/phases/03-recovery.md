---
id: recovery
title: Say what to do after the last attempt
depends_on: [backoff]
checks:
  - grep -q 'After the last attempt' recovery.md
proof:
  - cat recovery.md
---
## Goal
A person whose upload was given up knows what to do next.

## Context
`upload.sh` prints one line per attempt, with the status the server answered.

## Contracts
Produces: `recovery.md`.

## Done when
- `recovery.md` has a section "After the last attempt" that says how to read the last status, and
  when to run the upload again.

## Out of scope
Sending the message to anyone.
