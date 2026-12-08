---
id: plan
title: Print the steps a deploy would take
checks:
  - python3 deployctl.py plan | grep -q "upload to deploy.northwind.example"
proof:
  - python3 deployctl.py plan
---
## Goal

Add `deployctl plan`, which prints the steps a deploy would take.

## Done when

- `python3 deployctl.py plan` prints the build, upload and sign-in steps, one
  per line, from `deploy.ini`.
