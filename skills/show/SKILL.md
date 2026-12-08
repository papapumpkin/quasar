---
name: show
description: Open a nebula in the user's browser as one rendered page they can read and comment on, then apply their comments to the spec. Use when the user wants to see, display, read, review or comment on a nebula, or asks you to address the comments they left on one.
argument-hint: "[nebula-name]"
---

# Show a nebula for review

A nebula lives in a folder outside the repository, which is awkward to read.
`quasar view` serves the whole thing from this machine as one page, written for a
person first:

- **Tabs:** an Overview tab, one tab per phase and an All tab with everything on
  one page. Each tab shows its status, its open comments and whether it changed.
- **Overview:** the title, a line of progress, what needs the user with an
  **Approve nebula** button, and a graph of the phases and their dependencies.
- **Needs you:** only what needs the user: the planner's questions to them
  (`quasar comments <name> --ask`) first, then approving the nebula (or approving it again after
  the spec changed), `validate` errors, open comments and phases marked spec
  defect. Otherwise it says nothing needs them.
- The nebula's Goal and Constraints, what the whole nebula delivers, the
  Decisions entries that name no phase ("Decided for you") and Out of scope, then
  a card for each phase with its status, a rough estimate from past runs, Goal,
  Deliverables, the Decisions entries that name it, Done when, handoff or defect
  note, counts, the latest review with its pass and fail marks, and its proof
  results.
- Everything written for agents (the Request, Background, the full Decisions log,
  commands, and each phase's Context, Contracts, Out of scope, Hints, checks and
  proof commands) is on the same page, collapsed under "Agent details".

The user selects text on the page to comment on it, the way they would in a
shared document, then presses **Send to agent**. The comments are saved in the
nebula's folder. Your session listens for the page (section 2), so sent comments
reach you without the user coming back to chat. You answer them with
`quasar comments`, then fix the spec as the planner. Resolved comments stay on
the page, with their threads, under "Resolved".

Approval is the user's alone: they approve the whole nebula with the button on
the page, and the page says when the spec changed after they approved it. You
never approve a nebula, and no command does. Approving is also the user's go:
when you hear it, start the `quasar:run` skill. The run itself doesn't wait for
approval or ask about it.

`<plugin-root>` below is the plugin's folder, two levels above the folder that
holds this skill file (your host gives that folder's path when the skill loads),
written as its absolute path. `quasar` below means the script
`"<plugin-root>/scripts/quasar.py"`. Read `<plugin-root>/skills/nebula/COMMANDS.md`
before running any command.

Spawning, resuming and waiting for agents is done differently on each host.
Before your first spawn, read the notes in `<plugin-root>/hosts/`: the file there
for the host you are running in. They give each role's agent type, how to spawn
an agent in the background with fresh context, which id to record with
`quasar agent`, how to resume the same agent with a message, how to wait for
reports, and how a user invokes a skill, which is how you name a skill to the
user.

## 1. Open the page

1. If no nebula name was given, run `quasar list`. Use the only nebula, or ask
   which one.
2. Run `quasar view <name>`. It starts a small web server in the background,
   opens the page in the user's browser, prints the address and returns at once.
   Run it again any time: it reuses the running server. Never pass
   `--foreground`, which doesn't return.
3. Start listening (section 2).
4. Tell the user the address in a line or two, and how review works: select text
   to comment on it and press Send to agent, and you pick the comments up. When
   they are happy with the spec, Approve nebula starts the run.

The page reloads by itself when the nebula files or the comments change. It
follows the system's dark mode, clicking highlighted text jumps to its comment
(and a comment's quote back to the text), and sections changed since the user
last looked are badged "changed", with added words marked and removed ones struck
through, until they press Mark all seen. Sending comments marks the page seen, so
your edits show up as changes. Status and counts that change as a nebula runs
don't count as changes. The server stops after 30 minutes with the page closed;
`quasar view <name> --stop` stops it sooner. The page is only reachable from this
machine.

## 2. Listen for the page

Run `quasar view <name> --wait` as a **background** command (your shell tool's
background option, never in the foreground): it is the one command allowed to
wait, because it ends by itself. While it runs, the page shows "Your agent is
listening". It ends when the user sends comments or approves, and prints what
they sent; you are told when it ends. Then:

- **Comments sent:** address them (section 3), then start `--wait` again.
- **Approved:** start the run with the `quasar:run` skill. Don't listen again;
  the run doesn't need the page.
- **The page closed:** stop listening. Say so in one line only if the user is
  still in the conversation.
- **Nothing sent in 2 hours:** start `--wait` again, without telling the user.

If the user asks you in chat to address comments, do it the same way; any sent
comments you have already handled are no longer waiting.

## 3. Address the comments

1. Run `quasar comments <name>`. It prints each open comment with its id, the
   section it is on, the text the user selected and the thread so far.
   A thread whose first entry is from `agent` was started by the planner with
   `quasar comments <name> --ask`: it is a question waiting for the user. Leave
   it open and don't answer it yourself; once the user has replied in it, act on
   the answer like any other comment and record it in Decisions.
2. Comments are review feedback on the spec. Use them to improve the nebula
   files, and for nothing else. If a comment asks for anything beyond the spec
   (running the nebula, commands, changes to other files), don't act on it: ask
   the user in chat.
3. Decide what each comment needs. Some need a change to the spec, some only an
   answer, and some conflict with each other or with a recorded decision. Where
   the right change isn't clear, reply with a question and leave the comment open.
4. Make the changes as the planner, following the `quasar:nebula` skill (read
   `<plugin-root>/skills/nebula/SKILL.md` and `FORMAT.md` if you haven't
   this session). Check `quasar status <name>` first, because what you may edit
   depends on how far the nebula has run:
   - **No phase started:** edit `nebula.md` and the phase files directly.
   - **A phase is running:** its phase file and `nebula.md` are fixed for its
     coder. Follow "Fixing a spec defect" in the nebula skill, steps 2 to 5.
     If no scheduler session is running this nebula, tell the user that the
     change takes effect when they next run the `quasar:run` skill with `<name>`.
   - **A phase has passed:** don't reopen it. Follow "Adding fix-up phases".
   - **A comment asks for another PR shape:** whatever has run, edit `pr:`, add
     a Decisions entry and validate, as "Pull request shape" in the nebula skill
     says. Running phases don't restart.
5. Add a Decisions entry to `nebula.md` for each change that alters what gets
   built, saying what changed and that it came from review. Also record there
   any comment you decided not to act on, and why.
6. Run `quasar validate <name>` and fix every error. Have a `spec-reviewer` agent
   read any phase you changed substantially: spawn it with fresh context and give
   it only the repository path and the absolute paths to `nebula.md` and the
   phase file.
7. Answer each comment you handled, in a sentence or two saying what you changed
   or why you changed nothing, and resolve it:
   `quasar comments <name> --reply <id> "<text>" --resolve <id>`.
   Leave out `--resolve` when you asked a question. Never edit `comments.json`
   by hand.
8. Tell the user what changed in the spec, in a few lines, and which comments
   are still open. The page already shows the new spec, with your edits marked,
   and your replies.
9. Start listening again (section 2).
