# Running commands

In the quasar skills, `quasar` means `"${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py"`
(`${CLAUDE_PLUGIN_ROOT}` is the plugin folder, two levels above this file). Run it
directly from inside the repository, as one quoted path:
`"${CLAUDE_PLUGIN_ROOT}/scripts/quasar.py" status <name>`. If you keep it in a
variable, store only the path and run `"$Q" status <name>`. zsh doesn't split
variables, so a variable holding `python3 <path>` fails. Never run a bare `quasar`:
it could be an older program.

- **Never run a command that can wait forever.** No editors, pagers, prompts or
  watch modes. Add `< /dev/null` to anything that might read input (never a bare
  `cat`), and use your shell tool's time limit. macOS has no `timeout` command. Your
  shell may be zsh with the user's aliases, so don't keep a multi-word command in a
  variable or give a shell function a short name like `g`.
