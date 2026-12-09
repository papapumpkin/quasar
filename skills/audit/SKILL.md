---
name: audit
description: Audit a repository's code for real defects. Three independent reviewers (a generalist, an edge-cases lens and a safety lens) read the code, their findings are merged into distinct issues, and verifiers try to reproduce every bug and risk on throwaway checkouts; only what reproduces counts as confirmed. Use when the user asks to audit, review or find bugs in a codebase, a folder or a range of commits.
argument-hint: "[PATH ... | A..B]"
---

# Audit a codebase

An audit finds defects that reproduce. Three `auditor` agents read the
same code independently, each through its own lens; you merge their findings
into distinct issues; `verifier` agents try to show each bug and risk
with a command on a throwaway checkout. The report lists what was confirmed,
with the reproduction, and how each reviewer did, so the default mix of
reviewers can be re-checked on real audits.

An audit needs only a git repository. It is not dreaming: dreaming learns from
quasar's own run records and never reads code for bugs.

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

Rules for the whole audit:

- **Never commit, push or open anything**: no commits, branches, pull requests,
  issues or published pages. The audit never changes the user's checkout or
  branches; auditors only read, and verifiers work only in their own checkouts.
- **Never edit records by hand.** Everything under the audit's folder is written
  by `quasar audit`. A record it refuses is fixed by asking the agent again (see
  section 6), never by editing the stored files.
- **Raw replies go in the system temp directory.** For each reply you record,
  make a private file with `mktemp`, write the reply's JSON into it, run the
  `record` command on it, then `rm -f` it, whatever `record` said.

## 1. Start

Run `quasar audit start` with the user's scope:

- paths (`quasar audit start src lib/util.py`): those paths at `HEAD`;
- a range (`quasar audit start --range A..B`): the changes from `A` to `B`, at `B`;
- nothing: the whole repository at `HEAD`.

It prints JSON with the audit's `id`, `sha`, `range` and `paths`. Tell the user,
in one line, that only the committed code at that sha is audited: uncommitted
changes are not.

## 2. Review

1. `quasar audit checkout <id> review` prints the path of a throwaway checkout of
   the audited commit. All three auditors read it.
2. Run `quasar list`. If it shows any nebulas, the repository's nebula folder is
   the parent folder of `quasar dir <one of the listed names>`.
3. Spawn three `auditor` agents in parallel, one per lens: `general`,
   `edge-cases` and `safety`, each with fresh context. The reviewer id is the
   lens name. Give each only:
   the checkout's path, the sha, the scope (the paths, none meaning the whole
   repository, or the range), its reviewer id and lens, and the nebula folder
   when there is one. Nothing else from this conversation.
4. Each reply ends with a fenced `json` block. Write that JSON to a temp file and
   run `quasar audit record <id> findings <file>`. It prints the finding ids
   (`general-1`, `general-2`, ...).

## 3. Merge findings into issues

Read every recorded finding (`<audit dir>/findings/*.json`) and group them into
distinct issues yourself:

- Findings go in the same issue only when fixing one problem would fix all of
  them. A finding unlike any other is an issue on its own.
- Every finding id is in exactly one issue.
- Each issue has a short `title`, the most precise `location` (`path:line`), a
  neutral `description` (one or two sentences saying what is wrong, not who
  found it or from what angle) and a `severity`: the highest of its findings
  (`bug` above `risk` above `nit`).
- An issue found by several lenses is not more likely to be real for that
  reason, and one found by a single lens is not less: lenses reading the same
  code are not independent confirmation of each other. Severity comes from what
  the findings show, and confirmation only from verification (section 4). Never
  order issues, or call one more certain, by how many lenses found it.

Write `{"issues": [{"finding_ids": [...], "title": ..., "location": ...,
"description": ..., "severity": ...}]}` to a temp file and run
`quasar audit record <id> issues <file>`. It numbers them `I1`, `I2`, ... in the
order given and prints each id with its severity. With no findings at all,
record `{"issues": []}`.

## 4. Verify bugs and risks

Only `bug` and `risk` issues are verified; nits are listed unverified.

1. Split the bug and risk issues into batches of about four.
2. For each batch, `quasar audit checkout <id> verify-<n>` (`verify-1`,
   `verify-2`, ...) makes its own checkout.
3. Spawn one `verifier` agent per batch, all in parallel, each with fresh
   context. Give each only
   its checkout's path, for each of its issues the id, title, location,
   description and severity, as recorded, and its time budget (step 4).
4. Each spawn message states a time budget of 20 minutes and tells the
   verifier: run `date` when you start and again before each issue; once 20
   minutes have passed since the start, stop and reply with what you have.
   Record each issue not yet settled as `unconfirmed`, with an explanation that
   starts with `time budget spent`, the most likely `kind`, `files: []`, and
   `command` and `output` either as empty strings or as the last command you
   ran for it and its output. A verifier tracks the budget itself because the
   orchestrator cannot stop one on time on every host, and one slow
   verification would otherwise hold up the audit and inflate its cost. Wait
   for every verifier's reply as usual; never stop one on time.
5. Write each reply's JSON to a temp file and run
   `quasar audit record <id> verifications <file>`.

## 5. Report

Start this section only once every verifier has returned a reply, usable or
handled under section 6, because `quasar audit clean` deletes the checkouts and
would pull one from under a verifier still using it. Run
`quasar audit report <id>`. It writes `report.md` in the audit's folder and
prints its path and the counts. Then run `quasar audit clean <id>`, which removes
the checkouts and keeps the records and the report.

## 6. When a reply fails

If an agent's reply has no parseable JSON block, or `record` refuses it, resume
that agent once with the error `record` printed (or say that its reply had no
JSON block) and record its new reply. If that fails too, carry on without it and
tell the user which reviewer or which issues are missing: a missing auditor's
findings are not in the audit, and a missing verifier's issues are reported as
not yet verified.

## 7. Tell the user

In a few lines:

- the counts `report` printed;
- each confirmed issue in one line: id, location and title, never how many
  lenses found it or a claim that it is more or less certain for that reason;
- the per-reviewer tally from the report's Reviewers table: confirmed issues
  each lens found and how many only it found. When a lens found no confirmed
  issue that only it found, say so: that is the evidence for re-checking the
  default mix of reviewers. The tally measures the lenses, not the issues;
- the issues whose verification explanation starts with `time budget spent`,
  because they are unconfirmed for lack of time, not because they failed to
  reproduce, and a re-run may settle them;
- anything left out under section 6;
- the report's path.

Then offer to plan a fix nebula from the report with the `quasar:nebula` skill. Don't
start one unless the user asks.
