---
id: status
title: Show the settings a deploy would use
depends_on: [plan]
checks:
  - python3 deployctl.py status | grep -q "target.host = deploy.northwind.example"
proof:
  - python3 deployctl.py status
---
## Goal

`deployctl plan` shows the steps, but to see what a deploy will use an operator
still opens `deploy.ini`. Add `deployctl status`, which prints the settings.

## Done when

- `python3 deployctl.py status` prints one line for every setting in
  `deploy.ini`, in the file's order, as `section.key = ...`.
- `python3 deployctl.py plan` still works.
- `tests/test_deployctl.py` covers `status`.
