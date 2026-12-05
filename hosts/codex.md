# Quasar on Codex

The skills and agent prompts are written for any host. They name agents by role
and describe actions in plain words. This file says how each of those is done in
OpenAI's Codex CLI. Read it before you first spawn, resume or wait for an agent.

## The plugin root

When a skill loads, Codex gives the path of its SKILL.md (in the `<skill>` block
it injects, and in the skills list as a short path such as `r2/run/SKILL.md`
whose root, here `r2`, the "Skill roots" table maps to an absolute folder).
`<plugin-root>` is the folder two levels above the folder holding SKILL.md: for
`.../plugins/cache/quasar/quasar/<version>/skills/run/SKILL.md`, it is
`.../plugins/cache/quasar/quasar/<version>`. Write it as that absolute path in
every command. Shell commands you run see neither `PLUGIN_ROOT` nor
`CLAUDE_PLUGIN_ROOT` (only hook commands get them), so never rely on either.

## Isolated coder pilot

For an isolated run, use the normal host scheduler with the guest-only coder
harness in the [local pilot guide](../docs/sbx-pilot.md). Both use the same
macOS account and the coder harness reuses the existing Codex sign-in.

## One-time setup: the agent types

Codex does not load the plugin's `agents/*.md`. Quasar's agents become Codex
custom agents only after this command has written them to
`${CODEX_HOME:-~/.codex}/agents/quasar-<role>.toml`:

```bash
python3 <plugin-root>/scripts/quasar.py codex-agents
```

Run it again after every plugin update, so the agents match the installed
prompts. `quasar.py codex-agents --check` exits 1 when they are missing or out
of date.

From inside the target repository, use the installed plugin to check host
dependencies, agent files on disk, and write access to Quasar state. Trusted mode
is the default. Set `QUASAR_CODER_RUNTIME=sbx` to include Docker Sandboxes in
the check after installing it and signing in with `sbx login`. For installation
options see [Host dependencies](../README.md#host-dependencies).

```bash
python3 <plugin-root>/scripts/quasar.py codex-preflight
```

The command honors `QUASAR_HOME` and removes its temporary write probe.
Verify hook trust, Git metadata writes and remote access separately as described
below. Verify the roles available to the live session before spawning.

Before your first spawn, check that `spawn_agent`'s `agent_type` parameter lists
the `quasar-<role>` types among its "Available roles". If they are missing, stop
and ask the user to run `python3 <plugin-root>/scripts/quasar.py codex-agents`
and restart Codex. Never spawn a quasar role as a default agent with its prompt
pasted in.

## Agent types

Each role has an agent type, written `quasar-<role>`:

| role | agent type |
| --- | --- |
| coder | `quasar-coder` |
| reviewer | `quasar-reviewer` |
| spec reviewer | `quasar-spec-reviewer` |
| dreamer | `quasar-dreamer` |
| auditor | `quasar-auditor` |
| verifier | `quasar-verifier` |

## Spawning an agent with fresh context

Call `spawn_agent` with `agent_type` set to the role's agent type,
`fork_turns: "none"`, a `task_name` no other agent in this session has (such as
`coder-<phase>` or `reviewer-<phase>-<round>`), and the inputs the skill lists
as the `message`. Always pass `fork_turns: "none"`: the default, `all`, hands the
agent your whole conversation, which breaks every reviewer's independence and
every "give it only ..." rule in the skills. With `none` the agent sees only its
instructions and the message, so put everything it needs in the message and
nothing else.

Every spawned agent runs alongside you, so spawning is already "in the
background". To spawn several in parallel, call `spawn_agent` for each before
you wait. An agent inherits your sandbox (see below).

## The id to record

`spawn_agent` returns the agent's task name, such as `{"task_name": "/root/coder-a"}`.
Pass that task name to `quasar agent <name> <phase> <role> <agent-id>`, and keep
it with the phase: it is how you resume the same agent later.

## Resuming the same agent

Call `followup_task` with `target` set to the agent's task name (the canonical
`/root/...` form or the short name you gave) and the message the skill gives.
The agent continues with its whole context from before. A new `spawn_agent` call
starts a different agent with fresh context, so never use one to resume.

## Waiting for reports

Codex sends no notification when an agent finishes. Call `wait_agent` (its
`timeout_ms` can be up to 3600000); it returns when an agent has an update, and
an agent that has finished has its final report delivered to you. Call it again
until the report you need has arrived. Never end your turn while an agent you
spawned is still working: under `codex exec`, your final answer ends the run and
stops every agent that hasn't reported. Run long shell commands, such as
`quasar check`, to completion.

## How a user invokes a skill

With a dollar sign: `$quasar:<skill>`, with arguments after it, for example
`$quasar:run <name>`, `$quasar:show <name>`, `$quasar:nebula` or
`$quasar:dream`. When a skill tells you to offer a skill to the user, write it
this way.

## Sandbox and network

A run creates worktrees and commits under `QUASAR_HOME` (default `~/.quasar`),
writes the nebula's state there, and uses the network for `git` and `gh`. The
least access that does all of this is the `workspace-write` sandbox with network
access and two extra writable roots, `QUASAR_HOME` and the repository's `.git`.
Codex keeps `.git` read-only even inside a writable workspace, so without it no
commit works anywhere. In `config.toml`:

```toml
sandbox_mode = "workspace-write"

[sandbox_workspace_write]
network_access = true
writable_roots = ["/Users/you/.quasar", "/path/to/repo/.git"]
```

or per run: `codex exec --sandbox workspace-write -c
sandbox_workspace_write.network_access=true --add-dir "$HOME/.quasar" --add-dir
"$PWD/.git" ...`. Agents inherit these settings. Whether `gh` can read its stored
credentials inside the sandbox is not known; if opening the pull request fails
there, say so in your final report.

## The guard hook and its trust

The plugin's `PreToolUse` hook runs `scripts/guard.py` on every shell command
(tool name `Bash`, the command in `tool_input.command`, as in Claude Code) and
blocks the git and `gh` mistakes listed in the README's Safety section; the
model sees "Command blocked by PreToolUse hook: quasar guard: ...". Codex
**silently skips plugin hooks until the user trusts them**, so an untrusted
guard protects nothing:

- In interactive `codex`, accept Codex's offer to trust the plugin's hooks
  ("Trust all and continue"). Codex records the trust in `config.toml` under
  `hooks.state`, and later `codex exec` runs use it.
- For a single `codex exec` run, `--dangerously-bypass-hook-trust` runs the hooks
  without trusting them.

Trust is tied to the plugin's exact content: after every plugin update all its
hooks count as modified and stop running until trusted again.

The guard judges a command by its text and the hook's `cwd`, which under Codex
was always the session's folder. A command run in a worktree through the shell
tool's `workdir` argument, rather than by `cd <worktree> && ...`, may not be
recognised as running in `QUASAR_HOME`. The coder's prompt already has it start
every command with `cd <worktree> && `, which the guard does recognise.
