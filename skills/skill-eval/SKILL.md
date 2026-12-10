---
name: skill-eval
description: Measure what a skill or agent prompt actually teaches a model, atom by atom, and edit it by the evidence. Use when the user wants to know whether a skill or prompt helps, wants to shorten or trim one, or wants to check that an edit didn't lose anything it used to teach.
argument-hint: "<skill-or-prompt-file>"
---

# Evaluate a skill

`skilleval.py` measures where a file changes what a model answers. It:

1. **Atomizes** the file into about 25 atoms. An atom is one idea from the file
   as a question plus the answer the file implies. A `proposition` is a general
   idea; a `contract` is an exact detail (a command, flag, exit code, path or
   ordering rule). Atoms whose question gives the answer away are dropped.
2. **Probes** each question twice, *without* and *with* the file in context
   (Haiku answers, no tools), and a stronger model (Sonnet) judges each answer
   leniently (is the idea right?) and strictly (are the exact names, values and
   steps right?). Models usually know concepts but not specifics, so strict is
   where a skill earns its keep.
3. Classifies each atom per mode:

| without | with | outcome | what to do |
| --- | --- | --- | --- |
| pass | pass | `redundant` | the model already knew it; the text may be cut |
| pass | fail | `harmful` | the file made the model worse; fix first |
| fail | pass | `novel` | the file teaches this; keep it |
| fail | fail | `ineffective` | the file tries but fails; rewrite |

Decide mainly by **strict** outcomes, but treat an atom harmful in *either* mode
as harmful, as the report does.

`<plugin-root>` below is the plugin's folder, two levels above the folder that
holds this skill file (your host gives that folder's path when the skill loads),
written as its absolute path. `skilleval.py` below means
`"<plugin-root>/scripts/skilleval.py"`, run directly as one quoted path from the
root of the repository that holds the file being evaluated. Read
`<plugin-root>/skills/nebula/COMMANDS.md` before running any command. `skilleval.py <command> --help` gives every flag and file
format.

## Cost

Probing calls real models through `claude -p` and costs money: a few dollars per
skill at most with Haiku answering and Sonnet judging. `--samples 3` roughly
triples the probe's cost. Every call is cached on disk, so re-running on
unchanged files is free. Re-sampling a regression (`resample`, 9 samples of
each file) costs about $0.07 per regressed atom on the default models, and a
larger `--samples` pays only for the extra samples.

## Where results live

Keep everything in the evaluated file's repository, in `evals/skills/<target>/`,
where `<target>` is the skill's or agent's frontmatter `name`, or a short
kebab-case name for a file without one:

- `atoms.json`: the atom set, a permanent eval set; never edit it by hand;
- `results-baseline.json`: the probe of the original file;
- `results.json`: the probe of the edited file;
- `resample.json`: the re-sample of `compare`'s regressions, if there were any;
- `waivers.json`: only if you needed waivers.

Commit them so later edits can be compared against the baseline.

## Workflow

1. **Atomize.**
   `skilleval.py atomize <file> --out evals/skills/<target>`
   Skim `atoms.json`. If the atoms are poor (vague, duplicated, missing the
   file's main points), draw a fresh set with a different draw number,
   `--draw 1`, or ask for more with `--count 35`. Re-running unchanged returns
   the cached set.
2. **Probe the baseline.**
   `skilleval.py probe <file> --atoms evals/skills/<target>/atoms.json --out evals/skills/<target>/results-baseline.json --samples 3`
   Use `--samples 3` for anything you will act on: an arm passes by strict
   majority of samples, which smooths out answers that flip between runs.
   `--samples 1` (the default) is fine for a first look.
3. **Read the report.**
   `skilleval.py report evals/skills/<target>/results-baseline.json`
   It lists harmful and ineffective atoms with their answers and marks the
   file's lines by strict outcome. `--html <out.html>` also writes a page.
4. **Edit, in this order.**
   - **Harmful first.** Find what in the text misled the model (ambiguity,
     contradiction, an outdated detail) and fix it.
   - **Ineffective next.** Rewrite the passage so the point is stated plainly,
     where the model will meet it, with the exact detail.
   - **Redundant last, and conservatively.** `redundant` means the model can
     *state* the idea when asked, not that it will *act* on it unprompted. Keep
     process and steering instructions and exact contracts (commands, flags,
     paths, orderings) even when redundant, unless the user wants them gone.
     Cut generic advice the model already knows. Novelty is a guide, not a
     verdict.
5. **Probe the edited file with the same atoms.**
   `skilleval.py probe <file> --atoms evals/skills/<target>/atoms.json --out evals/skills/<target>/results.json --samples 3`
6. **Compare.**
   `skilleval.py compare evals/skills/<target>/results-baseline.json evals/skills/<target>/results.json --skill <file> --no-harmful`
   It exits 1 if an atom the baseline taught (strict, with the file) is no
   longer taught, or if the edited file has a harmful atom; 2 if inputs are
   malformed, mismatched or stale (the file changed since it was probed:
   probe again). On 1 with regressions, three samples can't tell a sampling
   flip from a real loss, so re-sample the regressed atoms with fresh samples:
   `skilleval.py resample evals/skills/<target>/results-baseline.json evals/skills/<target>/results.json --skill <file> --out evals/skills/<target>/resample.json`
   and compare again with `--resample evals/skills/<target>/resample.json`
   added. Under `## Re-sampled regressions` each atom is a `flip` (it no longer
   fails and needs no waiver), a `loss` (the edit lost it: restore or rewrite
   what was lost and repeat steps 5–6) or `unresolved` (the samples can't
   decide yet, and it still fails: rerun `resample` with a larger `--samples`,
   for example `--samples 18`, before deciding). A new probe in step 5 needs a
   new re-sample. A pass is evidence, not proof: see below.

## What a pass shows

A passing `compare` shows that, for each rule the baseline taught, a question
naming its topic still gets the right answer from the file. It does not show
where the rule sits or that an agent at work would act on it, and the check
itself misses some removed or reversed rules. In one experiment with small
samples (four files, 72 deliberately broken copies) the probe noticed 17 of 24
deleted rules, 21 of 24 contradicted rules and 1 of 24 rules moved to the end
of the file; some missed deletions were rules the file states twice. Tell the
user this instead of calling an edit safe.

**Moved atoms.** `compare` also lists, under `## Moved atoms` and with no model
call, each atom the edit reordered relative to the others or pushed down the
file by more than `--push-threshold` (default 0.10 of the baseline file's
lines). Tell the user which rules moved and where
to, then put each back or keep the move knowingly. Add `--no-moved` when a move
should fail the comparison. A line starting `Moved check skipped:`
means moves were not checked, for the reason it gives (no `--skill`, or atoms
written before `atomize` recorded the file's text): say so.

**Experimental methods.** The same experiment
(`<plugin-root>/docs/experiments/2026-12-04-skilleval-behavior.md`) recommended
none of these. Do not rely on them to approve an edit:

- scenario probes (`probe --scenarios`): caught 44.4% of broken rules against
  this probe's 54.2%;
- context padding (`probe --context`): lowered the scenario probe's catch rate
  on moved rules from 5 of 24 to 2 of 23;
- transcript grading (`transcripts`): not measured;
- paired tasks (`tasks`): caught 2 of 6 usable pairs.

## Waivers

Some failures can't be fixed by editing the file: a sampling flip on text you
didn't edit that you can't re-sample, or a bad atom (its expected answer is wrong or it tests something
the file doesn't say). For those only, pass
`--waivers evals/skills/<target>/waivers.json`: a JSON object mapping atom id to
the reason, for example `{"a07": "sampling flip; its lines were not edited"}`.
Write a real reason for each, keep waivers few, and never waive a regression in
text you changed.

`compare` prints each waived atom's verdicts under its reason, as
`- with, new: strict 1/3 TFF, lenient 3/3 TTT` for the with and without arms
of the base and new results. Check your reason against those lines before you
rely on it. State counts about the with-skill arm in the forms `compare`
checks: `every answer passes <mode>`, `<mode> is K of N in both`,
`<mode> is K of N against K2 of N2 in the base` or
`<mode> was K of N in the base and is K2 of N2 now`, with `<mode>` strict or
lenient and the counts in digits. A claim the record contradicts fails
`compare`, even though the atom stays waived.

A regression the re-sample calls `loss` is never waived as a sampling flip:
with `--resample`, a reason that says `sampling flip` on a `loss` is a
contradicted claim. A `flip` needs no waiver.

## Report back

Tell the user the outcome counts before and after, what you changed, which
redundant passages you kept and why, any waivers, and the `compare` result
with any moved atoms.
