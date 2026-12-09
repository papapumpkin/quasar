---
name: dream
description: Learn from this repository's past nebulas. Runs the quasar dreamer, which reads what past runs teach, updates the repository's lessons for the planner and reports corrections worth turning into checks. Use when the user asks to dream, learn from past nebulas or runs, or update or show quasar's lessons.
argument-hint: "[show]"
---

# Dream: learn from past nebulas

Quasar keeps a record of every nebula it ran. The dreamer reads it, keeps a short
**lessons file** for the planner, and reports recurring corrections that a check
or a guidance change could stop. It runs after every run of the `quasar:run` skill; this skill
runs it on demand, for example after pulling merged work, since outcomes come
from the local base branch. It also suggests ideas worth testing with an
experiment, and keeps them in the lessons file under ids (`I<n>`) until a
nebula planned from one has finished.

`<plugin-root>` below is the plugin's folder, two levels above the folder that
holds this skill file (your host gives that folder's path when the skill loads),
written as its absolute path. `quasar` below means the script
`"<plugin-root>/scripts/quasar.py"`. Read `<plugin-root>/skills/nebula/COMMANDS.md`
before running any command, and run every command from inside the repository.

Spawning, resuming and waiting for agents is done differently on each host.
Before your first spawn, read the notes in `<plugin-root>/hosts/`: the file there
for the host you are running in. They give each role's agent type, how to spawn
an agent in the background with fresh context, which id to record with
`quasar agent`, how to resume the same agent with a message, how to wait for
reports, and how a user invokes a skill.

## Show the lessons

If the user only wants to see the lessons, run `quasar lessons --all` and show
them what it prints (the Lessons, the Watching entries and the kept Ideas),
with the file's path from `quasar lessons --path`. It leaves out the `why:` line
that says why each entry exists; if the user asks why, run
`quasar lessons --all --why` instead. Spawn nothing. If it reports errors, say so and offer to dream, which repairs the file.

## Dream

1. Spawn one `dreamer` agent with fresh context. Give it only the absolute
   repository path and the absolute path of `<plugin-root>/scripts/quasar.py`.
   Give it no nebula name: an on-demand dream covers every nebula and isn't recorded in any
   ledger.
2. Its report ends with a `DREAM` block. If it has none, tell the user the dream
   failed, in one line, and stop.
3. Tell the user, in a few lines:
   - what changed in the lessons (the `Lessons:` line), and the lessons file's
     path from `quasar lessons --path`;
   - each `Harden:` item, with its layer, where and evidence. When there are any,
     offer to plan a hardening nebula for them with the `quasar:nebula` skill;
   - each `Try:` item, when not `- none`: its id (`I<n>`), the hypothesis and
     what an experiment would compare. The lessons file keeps them, so the user
     can pick one by id now or later. Offer to plan any the user picks, as an
     experiment or as a nebula with the `quasar:nebula` skill, quoting it in
     `## Request` with the source `idea I<n>`. Any of them can also be taken as
     a moonshot ("Moonshot nebulas" in the nebula skill); never plan or
     start one yourself;
   - the dreamer's Notes, when not "none".
