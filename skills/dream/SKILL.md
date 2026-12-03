---
name: dream
description: Learn from this repository's past nebulas. Runs the quasar dreamer, which reads what past runs teach, updates the repository's lessons for the planner and reports corrections worth turning into checks. Use when the user asks to dream, learn from past nebulas or runs, or update or show quasar's lessons.
argument-hint: "[show]"
---

# Dream: learn from past nebulas

Quasar keeps a record of every nebula it ran. The dreamer reads it, keeps a short
**lessons file** for the planner, and reports recurring corrections that a check
or a guidance change could stop. It runs after every `/quasar:run`; this skill
runs it on demand, for example after pulling merged work, since outcomes come
from the local base branch. It also suggests ideas worth testing with an
experiment.

`quasar` below means the script `"${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py"`. Read
`${CLAUDE_PLUGIN_ROOT}/skills/nebula/COMMANDS.md` before running any command, and
run every command from inside the repository.

## Show the lessons

If the user only wants to see the lessons, run `quasar lessons --all` and show
them what it prints, with the file's path from `quasar lessons --path`. Spawn
nothing. If it reports errors, say so and offer to dream, which repairs the file.

## Dream

1. Spawn one `quasar:dreamer` agent. Give it only the absolute repository path
   and the absolute path of `${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py`. Give it no
   nebula name: an on-demand dream covers every nebula and isn't recorded in any
   ledger.
2. Its report ends with a `DREAM` block. If it has none, tell the user the dream
   failed, in one line, and stop.
3. Tell the user, in a few lines:
   - what changed in the lessons (the `Lessons:` line), and the lessons file's
     path from `quasar lessons --path`;
   - each `Harden:` item, with its layer, where and evidence. When there are any,
     offer to plan a hardening nebula for them with the `quasar:nebula` skill;
   - each `Try:` item, when not `- none`: the hypothesis and what an experiment
     would compare. Offer to plan an experiment for any the user picks; never
     start one yourself;
   - the dreamer's Notes, when not "none".
