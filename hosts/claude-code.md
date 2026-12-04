# Quasar on Claude Code

The skills and agent prompts are written for any host. They name agents by role
and describe actions in plain words. This file says how each of those is done in
Claude Code. Read it before you first spawn, resume or wait for an agent.

## The plugin root

Claude Code shows each skill's folder as "Base directory for this skill" when the
skill loads. `<plugin-root>` is the folder two levels above it: for
`.../quasar/<version>/skills/run`, it is `.../quasar/<version>`. Write it as that
absolute path in every command. (`${CLAUDE_PLUGIN_ROOT}` holds the same path, but
only hook commands can rely on it, so the skills don't use it.)

## Agent types

Each role has an agent type, written `quasar:<role>`:

| role | agent type |
| --- | --- |
| coder | `quasar:coder` |
| reviewer | `quasar:reviewer` |
| spec reviewer | `quasar:spec-reviewer` |
| dreamer | `quasar:dreamer` |
| auditor | `quasar:auditor` |
| verifier | `quasar:verifier` |

## Spawning an agent with fresh context

Use the Agent tool with `subagent_type` set to the role's agent type and the
inputs the skill lists as the prompt. Every agent of these types starts with
fresh context: it sees only that prompt, never this conversation, so put
everything it needs in the prompt and nothing else. Never use the `fork` type,
which inherits the conversation.

To spawn in the background, set `run_in_background: true`. To spawn several in
parallel, make all the Agent calls in one message.

## The id to record

The Agent tool's result gives the new agent's ID. Pass that to
`quasar agent <name> <phase> <role> <agent-id>`, and keep it with the phase: it
is how you resume the same agent later.

## Resuming the same agent

Use SendMessage addressed to the agent's ID, with the message the skill gives.
The agent continues with its whole context from before. A new Agent call starts
a different agent with fresh context, so never use one to resume.

## Waiting for reports

A background agent's final report arrives as a notification when it finishes,
and a background shell command's when it exits. Don't poll for them: carry on
with other work, and when there is none, wait for the next notification.

## How a user invokes a skill

As a slash command: `/quasar:<skill>`, with arguments after it, for example
`/quasar:run <name>`, `/quasar:show <name>`, `/quasar:nebula` or
`/quasar:dream`. When a skill tells you to offer a skill to the user, write it
this way.
