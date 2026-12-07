# Running commands

In the quasar skills, `<plugin-root>` is the plugin's folder, two levels above this
file's folder (the one holding `scripts/`, `skills/` and `hosts/`), and `quasar`
means `"<plugin-root>/scripts/quasar.py"`. Write `<plugin-root>` as its absolute
path. Run the script directly from inside the repository, as one quoted path:
`"<plugin-root>/scripts/quasar.py" status <name>`. If you keep it in a
variable, store only the path and run `"$Q" status <name>`. zsh doesn't split
variables, so a variable holding `python3 <path>` fails. Never run a bare `quasar`:
it could be an older program.

- **Never run a command that can wait forever.** No editors, pagers, prompts or
  watch modes. Add `< /dev/null` to anything that might read input (never a bare
  `cat`), and use your shell tool's time limit. macOS has no `timeout` command. Your
  shell may be zsh with the user's aliases, so don't keep a multi-word command in a
  variable or give a shell function a short name like `g`.
- **Keep your context small.** Everything you read stays in your context and is
  paid for again every later turn. Read a file once and work from that; read it
  again only if it changed since. In a large file, find the part you need with
  `grep -n` and read only that range. Send long output you only consult (a verbose
  test run, a long log, upstream changes you rebase onto) to a file, then read its
  end or the lines you need; commands that shorten their own output, such as
  `quasar check`, need no help. Look at images such as screenshots only when you
  must judge them, a few at a time. This never replaces reading in full what your
  instructions require: the spec, the proof, and the diff you review or audit.
