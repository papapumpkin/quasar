"""Skill evaluation: measure what a skill teaches a model, atom by atom.

The command line: the parser of every subcommand and `main`, which runs the one given.
"""

from __future__ import annotations

import argparse
import datetime
import sys

from quasar_core.skilleval import atomizer
from quasar_core.skilleval import common
from quasar_core.skilleval import comparing
from quasar_core.skilleval import judge_check
from quasar_core.skilleval import modelcall
from quasar_core.skilleval import mutation_tests
from quasar_core.skilleval import paired_tasks
from quasar_core.skilleval import probing
from quasar_core.skilleval import pvalues
from quasar_core.skilleval import resampling
from quasar_core.skilleval import results_kinds
from quasar_core.skilleval import scenario_gen
from quasar_core.skilleval import transcript_grading


def alpha_text(raw: str) -> str:
    """raw as written, once alpha_value accepts it, so a file can store the level exactly as given."""
    pvalues.alpha_value(raw)
    return raw


def iso_date(raw: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {raw!r}") from None


class SourceAction(argparse.Action):
    """--source NAME: start a new (name, paths) pair in args.sources."""

    def __call__(self, parser, namespace, value, option_string=None):
        namespace.sources = [*(namespace.sources or []), (value, [])]


class SessionsAction(argparse.Action):
    """--sessions PATH: add a path to the --source before it."""

    def __call__(self, parser, namespace, value, option_string=None):
        if not namespace.sources:
            parser.error("--sessions must follow the --source it belongs to")
        namespace.sources[-1][1].append(value)


def positive_int(raw: str) -> int:
    n = int(raw)
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {n}")
    return n


def non_negative_fraction(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if not 0 <= value < float("inf"):
        raise argparse.ArgumentTypeError(f"{raw!r} is not a number of at least 0")
    return value


def non_negative_int(raw: str) -> int:
    n = int(raw)
    if n < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {n}")
    return n


def add_model_options(sp: argparse.ArgumentParser) -> None:
    """The options every model-calling command takes."""
    sp.add_argument("--cache", default=str(modelcall.default_cache_dir()), metavar="DIR",
                    help="model-call cache (default: $QUASAR_SKILLEVAL_CACHE or ~/.cache/quasar-skilleval)")
    sp.add_argument("--jobs", type=positive_int, default=modelcall.DEFAULT_JOBS, metavar="N",
                    help=f"model calls to run in parallel (default {modelcall.DEFAULT_JOBS})")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="skilleval.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("atomize", help="split a skill file into atoms (question and answer pairs)")
    sp.description = ("Split a skill file into atoms: one call to the atomizer model, then a leak "
                      "check per atom with the same model. Malformed and leaking atoms are dropped "
                      "and counted. Writes DIR/atoms.json, which also records the file's text "
                      "(skill_text) so that compare can tell when an edit moved an atom's lines.")
    sp.add_argument("skill", metavar="SKILL", help="the skill or prompt file to split")
    sp.add_argument("--out", required=True, metavar="DIR", help="directory to write atoms.json in")
    sp.add_argument("--count", type=positive_int, default=25, help="about how many atoms to ask for (default 25)")
    sp.add_argument("--model", default=modelcall.SONNET,
                    help=f"atomizer and leak-check model (default {modelcall.SONNET})")
    sp.add_argument("--draw", type=non_negative_int, default=0, metavar="N",
                    help="draw number: a different N gives a fresh, separately cached set of atoms (default 0)")
    add_model_options(sp)
    sp.set_defaults(func=atomizer.cmd_atomize)

    sp = sub.add_parser("scenarios", help="turn each atom into a situation where its rule should apply",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Write one scenario per atom with the atomizer model: a short, concrete moment in
an agent's work where the atom's rule should decide what happens next, without
naming the rule, and the action the rule requires there. Atoms with no honest
scenario are dropped and counted as invalid; each scenario is then leak-checked
with the same model, and those whose situation names the rule, states the action
or makes it obvious are dropped and counted. Scenarios are written once from the
original skill (exit 2 if SKILL's hash differs from the atoms' skill_sha256) and
reused for edited versions of it with `probe --scenarios`. Writes DIR/scenarios.json:

  {"version": 1, "skill": str, "skill_sha256": str, "atoms_file": str,
   "atoms_sha256": str, "model": str, "draw": int, "cost_usd": float,
   "dropped_leaks": int, "dropped_invalid": int,
   "scenarios": [{"id": "<atom id>", "situation": str, "action": str}]}

Scenarios are in the atoms' order. Paths are stored as given when relative and
as ~/... when under the home directory."""
    sp.add_argument("skill", metavar="SKILL", help="the skill file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="DIR", help="directory to write scenarios.json in")
    sp.add_argument("--model", default=modelcall.SONNET,
                    help=f"scenario writer and leak-check model (default {modelcall.SONNET})")
    sp.add_argument("--draw", type=non_negative_int, default=0, metavar="N",
                    help="draw number: a different N gives a fresh, separately cached set of scenarios "
                         "(default 0)")
    add_model_options(sp)
    sp.set_defaults(func=scenario_gen.cmd_scenarios)

    sp = sub.add_parser("probe", help="ask each atom without and with the skill, judge, classify")
    sp.description = ("Ask the answerer every atom's question in two arms, without and with the "
                      "skill in its system prompt, --samples times each; the judge grades every "
                      "answer leniently and strictly in one call. An arm passes an atom when a "
                      "strict majority of its samples pass, and each atom gets an outcome per "
                      "mode: redundant, harmful, novel or ineffective. With --scenarios, each atom "
                      "that has a scenario is asked as its situation instead, and the proposed next "
                      "action is judged against the required action (method scenario; else method "
                      "question). With --context, the file's text opens the answerer's system prompt "
                      "in every arm. With --placebo FILE, every atom is also asked in a third arm, "
                      "placebo, whose system prompt is the with-arm's with FILE in place of the skill: "
                      "an unrelated instruction document, fitted to the skill's word count (repeated "
                      "with a blank line between copies, then cut at the first whole line that "
                      "reaches the count). An atom whose without-arm fails and whose with-arm passes "
                      "is then novel only when the placebo arm fails; when it passes too the outcome "
                      "is nonspecific: any instruction document gets the answer right, so there is no "
                      "evidence that the skill teaches it. evals/placebo.md is the recommended "
                      "placebo. The results store method, context_sha256, scenarios_file and "
                      "scenarios_sha256, and with --placebo a placebo arm per atom, placebo_file and "
                      "placebo_sha256 (of FILE as given). Exits 2 if the scenarios were not made from "
                      "ATOMS_JSON, or if the placebo file is missing, unreadable or has no words, or "
                      "SKILL has none to fit it to. Writes RESULTS_JSON only when every call succeeded.")
    sp.add_argument("skill", metavar="SKILL",
                    help="the skill file to probe (may be an edited version of the atomized one)")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="RESULTS_JSON", help="the results file to write")
    sp.add_argument("--answerer", default=modelcall.HAIKU,
                    help=f"model that answers the questions (default {modelcall.HAIKU})")
    sp.add_argument("--judge", default=modelcall.SONNET,
                    help=f"model that grades the answers (default {modelcall.SONNET})")
    sp.add_argument("--samples", type=positive_int, default=1, metavar="N",
                    help="answers per arm per atom; an arm passes by strict majority (default 1)")
    sp.add_argument("--scenarios", metavar="SCENARIOS_JSON",
                    help="ask the scenarios from this file (written by scenarios) instead of the questions")
    sp.add_argument("--context", metavar="FILE",
                    help="put this file's text before the answerer's system prompt in every arm, so "
                         "the skill has to hold its own among other instructions")
    sp.add_argument("--placebo", metavar="FILE",
                    help="also ask every atom with this unrelated instruction document, fitted to the "
                         "skill's word count, in place of the skill; an atom it teaches too is "
                         "nonspecific, not novel (recommended: evals/placebo.md)")
    add_model_options(sp)
    sp.set_defaults(func=probing.cmd_probe)

    sp = sub.add_parser("report", help="show outcomes per atom and per skill line")
    sp.description = ("Print a Markdown report of a probe's results: a summary with the method, "
                      "outcome counts, a Significance section (how many novel and harmful verdicts "
                      "hold up under an exact test corrected across the file, the smallest p the "
                      "sample count allows, and the borderline atoms; see stats), the harmful and "
                      "ineffective atoms (and, for results with a "
                      "placebo arm, the nonspecific ones, with the placebo arm's answers) with what "
                      "was asked and their answers, and the skill's lines marked by strict outcome. "
                      "Exits 2 if the "
                      "results, their atoms file or their scenarios file are malformed, missing or "
                      "stale, or the results' method is unknown. For transcripts results it lists the "
                      "atoms by most violations, then those applied but never violated, then those "
                      "never applicable, with their evidence; it shows each atom's question when the "
                      "atoms file is present and unchanged, else only the ids, with a note. For tasks "
                      "results it prints the per-arm summary and a task-by-arm table of passes over "
                      "non-errored runs and tampered runs.")
    sp.add_argument("results", metavar="RESULTS_JSON", help="results written by probe, transcripts or tasks")
    sp.add_argument("--skill", metavar="FILE",
                    help="the file to annotate per line (default: the atoms file's skill)")
    sp.add_argument("--html", metavar="OUT", help="also write a self-contained HTML report to OUT")
    sp.set_defaults(func=results_kinds.cmd_report)

    sp = sub.add_parser("stats", help="give each verdict of a probe an exact p-value and a q-value across the file",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Show how much each verdict of a question or scenario probe is worth. It is
arithmetic on the strict verdicts in RESULTS_JSON alone: no model call, and no
atoms, scenarios or skill file is read. It never changes an outcome or an exit
status. Exit 0, or 2 for other results (transcripts, tasks), malformed results or
a bad --alpha.

It prints one row per atom, in results order: its strict outcome, how many of
the n samples passed strict in each arm (k/n), p, q, supported and borderline.

- p: the one-sided Fisher exact test that the with-skill arm passes more often
  than the without arm. If the skill made no difference, p is the chance that
  the with arm would get at least as many of the passes as it did, with both
  arms' sizes and the total number of passes fixed; a small p means the gap is
  unlikely to be luck. With a placebo arm, p is the larger of that p and the
  same test against the placebo arm, since the file must beat both. For a
  harmful atom it tests the other way: that the without arm passes more often.
  Redundant and ineffective atoms have no p (shown as -).
- q: the Benjamini-Hochberg adjusted p. About 25 atoms are tested per file, so
  at 0.05 about one would look significant by chance; q corrects for testing
  them all at once (it controls the share of false findings), within this file,
  separately for the novel atoms (with the nonspecific ones) and the harmful.
- supported: q is at most --alpha. The per-file count of supported atoms counts
  novel and harmful atoms only, not nonspecific ones.
- borderline: one changed verdict in an arm that decides the outcome (without
  and with, and the placebo for an atom the file teaches) would change whether
  that arm passes its strict-majority vote, and so the outcome.
- smallest possible p (the p floor): 1 / C(2n, n), reached when every sample
  passes in one arm and none in the other. At --samples 3 it is 0.05, so after
  the correction few atoms can be supported, and only when nearly every tested
  atom sits at the floor; at 5 it is about 0.004, at 9 about 0.00002.

Markdown by default; --json prints one object with samples, alpha, p_floor,
supported ({novel, harmful}), borderline (ids), placebo_sha256 and atoms (each
with id, outcome, passes per arm, p_novel, q_novel, p_harmful, q_harmful,
supported and borderline; null where there is no p)."""
    sp.add_argument("results", metavar="RESULTS_JSON", help="results written by probe")
    sp.add_argument("--alpha", type=pvalues.alpha_value, default=pvalues.DEFAULT_ALPHA, metavar="A",
                    help="significance level that q must not exceed for supported, strictly between 0 "
                         f"and 1 (default {float(pvalues.DEFAULT_ALPHA):g})")
    sp.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    sp.set_defaults(func=results_kinds.cmd_stats)

    sp = sub.add_parser("compare", help="check that an edited skill still teaches what the base taught",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Compare two probes of the same atoms, asked the same way (same method,
context file, scenarios file and placebo file, so a probe with a placebo arm
and one without, or two with different placebo files, exit 2). A regression
is an atom whose with-skill arm passes strict in BASE and fails strict in
NEW; the placebo arm does not decide regressions. Exits 1 on any unwaived
regression (or, with --no-harmful, any unwaived harmful atom in NEW; or, with
--no-moved, any unwaived moved atom), 2 on malformed, mismatched or stale
inputs, else 0.

Under each waiver, four lines show the atom's verdicts in the with and
without arms, BASE then NEW, as "strict K/N V, lenient K/N V": K passes of N
samples and V the verdicts in sample order (T true, F false). The reason is
then checked for these claims, read as claims about the with-skill arm, in
either mode (strict or lenient), with K and N written as digits:

  every answer passes <mode>, all answers pass <mode>
                every NEW verdict passes (not a claim directly after "not ")
  <mode> is K of N in both
                BASE and NEW each pass K of N
  <mode> is K of N against K2 of N2 in the base
                NEW passes K of N and BASE K2 of N2
  <mode> was K of N in the base and is K2 of N2 now
                BASE passes K of N and NEW K2 of N2

Each claim found gets a line saying it holds or is contradicted, with the
vectors that decide it; nothing else in a reason is checked. A waiver whose
reason has a contradicted claim, even one with nothing to waive in this run,
still waives its atom but makes compare exit 1.

A probe cannot see that a rule was moved: a question that names its topic
finds the rule wherever it sits. So compare also reports moved atoms, under
"## Moved atoms", from the text alone (no model call). The baseline file is
the one the atoms were made from; the edited file is --skill.

  located      the atom's baseline lines, ignoring trailing whitespace on each
               line, appear as one block exactly once in the edited file. An
               atom whose lines appear nowhere or more than once is not
               located: it was edited, removed or is ambiguous, which the
               probes cover, and it is never reported as moved.
  shift        (the atom's first line in the edited file - its first line in
               the baseline file) / the number of lines in the baseline file
  pushed down  the shift is greater than --push-threshold
  reordered    the atom changed position relative to other located atoms. When
               several changed order, the reordered ones are the fewest atoms
               whose removal leaves the rest in their baseline order; among
               equally small sets, the one whose atoms' first lines changed
               most, then the one holding the higher atom ids. Atoms that
               start on the same baseline line are not ordered against each
               other.
  moved        reordered or pushed down

Each moved atom is listed with its old and new lines, its shift and which of
the two it is, then one line counts the atoms located, moved and not located.
The check needs --skill, an atoms file that records the baseline's text
(atomize writes it as skill_text; older atoms files have none) and a BASE
probed on that baseline file. Otherwise one line says the check was skipped
and why, and the exit status is as without it.

With --resample FILE, written by resample for this BASE and NEW, a new
section "## Re-sampled regressions" (after "## Moved atoms") gives each
regression's fresh samples, p, q and verdict (see resample --help), waived
atoms marked "(waived)". A flip no longer counts as a regression, is left out
of "## Regressions" and is named on a line "Re-sampled as sampling flips:"
under the result; a loss or an unresolved atom still fails unless waived. A
waiver reason saying "sampling flip" is a claim too: it holds on a flip and is
contradicted on a loss (undecided, with no claim line, on an unresolved atom).
Exits 2 when FILE is missing or malformed (including an alpha that is not
strictly between 0 and 1, or a first_sample other than the larger of the
probes' samples), was made from other BASE or NEW files, or re-sampled other
atoms than the regressions. Without --resample nothing of this appears."""
    sp.add_argument("base", metavar="BASE_JSON", help="results.json of the original skill")
    sp.add_argument("new", metavar="NEW_JSON", help="results.json of the edited skill")
    sp.add_argument("--skill", metavar="FILE",
                    help="the edited skill; exit 2 if it changed since NEW was probed. Moved atoms "
                         "are looked for in it")
    sp.add_argument("--no-harmful", action="store_true",
                    help="also fail when NEW has an unwaived harmful atom (lenient or strict)")
    sp.add_argument("--no-moved", action="store_true",
                    help="also fail when an unwaived atom was moved (reordered or pushed down)")
    sp.add_argument("--push-threshold", type=non_negative_fraction, default=comparing.DEFAULT_PUSH_THRESHOLD,
                    metavar="FRACTION",
                    help="an atom is pushed down when its shift is greater than this share of the "
                         f"baseline file's lines (default {comparing.DEFAULT_PUSH_THRESHOLD:.2f})")
    sp.add_argument("--waivers", metavar="FILE",
                    help="JSON object of atom id to reason; waived atoms don't fail the comparison "
                         "and a waived moved atom is listed with the waivers (a missing file means "
                         "no waivers); each is shown with its atom's verdicts, and a reason's "
                         "contradicted claim exits 1 (see above)")
    sp.add_argument("--resample", metavar="RESAMPLE_JSON",
                    help="the file resample wrote for BASE and NEW: sampling flips it finds no longer "
                         "fail the comparison, and real losses still do (see above)")
    sp.set_defaults(func=results_kinds.cmd_compare)

    sp = sub.add_parser("resample", help="ask compare's regressed atoms again with fresh samples of both files",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = f"""\
Re-ask only the atoms compare BASE NEW lists as regressions (waived or not),
with more, fresh samples of the base file and of the edited one, and write
them to RESAMPLE_JSON for compare --resample, which decides from them which
regressions were sampling flips. Three samples per arm cannot tell a flip
from a real loss on a borderline atom; this command can, for about $0.07
per regressed atom at 9 samples on the default models.

What is asked: each regressed atom's question (or, for scenario probes, its
situation) in the with-skill arm, --samples times with BASE's file (--base-skill)
in the system prompt and --samples times with NEW's file (--skill), built
exactly as probe built it (same method, --context and judge), by the
answerer and judge recorded in the results. Only the with-skill arm is asked:
a regression is defined by that arm alone, and the without arm's prompt does
not depend on the file. No placebo arm and no other atom is asked.

The samples use indices S to S+N-1, with S the larger of BASE's and NEW's
samples and N --samples. The sample index is part of the cache key, so these
answers are independent of the ones that flagged the atom (a test on those
would be biased toward confirming the regression), a rerun is free, and a
larger --samples pays only for the extra samples.

The verdict, which compare --resample computes from the strict verdicts (the
file stores no verdict), with kb and kn passes of N for BASE and NEW:
  p           the one-sided Fisher exact p that BASE passes more often than NEW
  q           p corrected by Benjamini-Hochberg across the re-sampled atoms
  loss        q is at most --alpha: the edit lost it (even when NEW still
              passes by majority, it passes significantly less often)
  flip        not a loss, and the fresh samples do not reproduce the regression
              by compare's rule: NEW passes by strict majority (2kn > N) or
              BASE fails by it (2kb <= N). Only a flip clears the gate.
  unresolved  neither: the samples cannot decide yet, and the atom still fails
              compare. Rerun with a larger --samples (for example 18), which
              reuses the samples already cached, before deciding.

It prints one line per atom and a summary line, and exits 0 whenever it
writes RESAMPLE_JSON, whatever the verdicts; 1 when a model call fails (no
file is written); 2, before any model call, when BASE or NEW is missing,
malformed or not a question or scenario probe; when they are not comparable
by compare's rules (method, context, scenarios and placebo files, atoms and
atoms file); when they record different answerer or judge models, or a bare
alias ({', '.join(results_kinds.ALIASES)}) that settings may have remapped; when they were
probed on the same file; when --skill, --base-skill or --context is not the
file the results were probed with (or --context is given for results probed
without one). Without --base-skill, the atoms file's recorded text is used
when BASE was probed on the file the atoms were made from."""
    sp.add_argument("base", metavar="BASE_JSON", help="results.json of the original skill")
    sp.add_argument("new", metavar="NEW_JSON", help="results.json of the edited skill")
    sp.add_argument("--skill", required=True, metavar="FILE", help="the edited file NEW was probed on")
    sp.add_argument("--base-skill", metavar="FILE",
                    help="the file BASE was probed on (default: the atoms file's recorded text, when "
                         "BASE was probed on the file the atoms were made from)")
    sp.add_argument("--out", required=True, metavar="RESAMPLE_JSON", help="the file to write")
    sp.add_argument("--samples", type=positive_int, default=resampling.DEFAULT_RESAMPLES, metavar="N",
                    help=f"fresh samples per file per atom (default {resampling.DEFAULT_RESAMPLES})")
    sp.add_argument("--alpha", type=alpha_text, default=f"{float(pvalues.DEFAULT_ALPHA):g}", metavar="A",
                    help="significance level that q must not exceed for a loss, strictly between 0 and 1; "
                         f"stored in the file, which compare uses (default {float(pvalues.DEFAULT_ALPHA):g})")
    sp.add_argument("--context", metavar="FILE", help="the context file BASE and NEW were probed with")
    add_model_options(sp)
    sp.set_defaults(func=results_kinds.cmd_resample)

    sp = sub.add_parser("mutate", help="write a copy of a skill with one atom broken on purpose",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Write a mutant of SKILL: a copy with one atom's lines (its `lines` range in
ATOMS_JSON) broken in one way, to ask whether an eval would notice. Kinds:

  delete      remove the atom's lines
  bury        move the atom's lines to the end of the file, after the text of
              --filler when given (else just after the last line)
  contradict  a model (--model) rewrites only the atom's lines to state a
              plausible but wrong rule, keeping their number; everything else
              is byte-identical. An empty, unchanged or wrongly sized rewrite
              is rejected, never cached, and asked for again with the same
              request, up to 5 requests in all; the first accepted one is
              used. When all 5 are rejected the command exits 1. cost_usd
              includes the rejected replies.

Probe the mutant with the original atoms (`probe MUTANT --atoms ATOMS_JSON`)
and compare it with the original's results. Exits 2 if SKILL's hash differs
from the atoms' skill_sha256 (the line ranges would point at other text), or
on an unknown --atom or --kind. Writes the mutant to FILE and a sidecar
FILE.mutation.json:

  {"version": 1, "original": str, "original_sha256": str, "atoms_sha256": str,
   "atom": str, "kind": str, "filler_sha256": str | null, "cost_usd": float}

Deleting an atom's lines does not remove its rule when the file states the rule
a second time elsewhere. With --check-restated and --kind delete, a model
(--model) reads the mutant and says whether it still states the atom's rule,
and the sidecar gains two fields (for other kinds the flag changes nothing):

  "restated": bool            the mutant still states the atom's rule
  "restated_lines": [int]     the mutant's line numbers that state it; empty
                              when restated is false

Restated means the mutant still states the atom's answer in substance: the rule
the answer gives (its value, limit, name, command or condition), in any wording
and even with less detail. Text that only mentions the topic without giving the
rule does not count. A reply that cites a line the mutant does not have, says
restated with no lines, or not restated with lines, is rejected, never cached
and asked for again, up to 5 requests in all; when all 5 are rejected the
command exits 1 naming the atom. cost_usd includes the check and its rejected
replies.

Paths are stored as given when relative and as ~/... when under the home
directory."""
    sp.add_argument("skill", metavar="SKILL", help="the skill file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--atom", required=True, metavar="ID", help="the id of the atom to break")
    sp.add_argument("--kind", required=True, metavar="KIND", help="delete, bury or contradict")
    sp.add_argument("--filler", metavar="FILE", help="text to bury the atom's lines under (kind bury)")
    sp.add_argument("--model", default=modelcall.SONNET,
                    help="model that rewrites lines for contradict and makes the --check-restated check "
                         f"(default {modelcall.SONNET})")
    sp.add_argument("--check-restated", action="store_true",
                    help="for kind delete, ask --model whether the mutant still states the atom's rule "
                         "and record restated and restated_lines in the sidecar")
    sp.add_argument("--out", required=True, metavar="FILE", help="the mutant file to write")
    sp.add_argument("--cache", default=str(modelcall.default_cache_dir()), metavar="DIR",
                    help="model-call cache (default: $QUASAR_SKILLEVAL_CACHE or ~/.cache/quasar-skilleval)")
    sp.set_defaults(func=mutation_tests.cmd_mutate)

    sp = sub.add_parser("mutation-test", help="break atoms on purpose and count how many a probe notices",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Test the eval: probe SKILL, pick --count of its catchable atoms by --seed (those
whose with-skill arm passes strict, by strict majority of samples), make one
mutant of each in every kind of --kinds (see `mutate --help`), probe every
mutant with the original atoms and the same probe options, and count what the
probe noticed. A mutant identical to the original is skipped and counted. A
contradict rewrite that is rejected (empty, unchanged or wrongly sized) is asked
for again, up to 5 requests in all, and the run exits 1 only when all 5 are
rejected; cost_usd includes the rejected replies.

  caught      the mutated atom's with-skill arm passes strict on the original
              and fails it on the mutant
  catch rate  caught / total, per kind and pooled ("all")
  collateral  the share of the other atoms in the probe (with --scenarios, the
              other atoms that have a scenario) whose with-skill strict verdict
              flips; null when there are none, and left out of collateral_mean

Exits 0 on success, 1 when no atom is catchable, 2 when SKILL's hash differs
from the atoms' skill_sha256, the scenarios were not made from ATOMS_JSON, a
kind is unknown or an input is malformed. Writes JSON:

  {"version": 1, "skill": str, "skill_sha256": str,
   "method": "question" | "scenario", "context_sha256": str | null,
   "filler_sha256": str | null, "cost_usd": float, "catchable": int,
   "mutants": [{"atom": str, "kind": str, "caught": bool,
                "outcome_before": str, "outcome_after": str,
                "collateral": float | null}],
   "summary": {"<kind>": {"caught": int, "total": int, "skipped": int},
               "all": {"caught": int, "total": int, "skipped": int},
               "collateral_mean": float | null}}

catchable is the number of catchable atoms; outcome_before and outcome_after are
the atom's strict outcomes.

A deleted rule the file states a second time elsewhere is still taught, so a
probe that does not catch that mutant is right, not blind. With
--check-restated, before each delete mutant is probed a model (--model) reads
it and says whether it still states the atom's rule. Restated means the mutant
still states the atom's answer in substance: the rule the answer gives (its
value, limit, name, command or condition), in any wording and even with less
detail; text that only mentions the topic without giving the rule does not
count. A malformed reply is rejected and asked for again as `mutate --help`
says; when every request is rejected the run exits 1 naming the atom, before
that mutant is probed. Every delete mutant in "mutants", and its kept sidecar,
then also has

  "restated": bool, "restated_lines": [int]

and when delete is among --kinds, "summary" also has

  "delete_unrestated": {"caught": int, "total": int}

the delete mutants whose restated is false and how many of those were caught,
printed as the row "delete (not restated)" (catch rate n/a when total is 0).
The delete and all rows still count every delete mutant, cost_usd includes the
checks, and the flag changes nothing for other kinds.

With --keep DIR, the original's probe
(original.results.json), each mutant (<atom>-<kind> plus SKILL's suffix), its
sidecar and its probe (<atom>-<kind>.results.json) are kept in DIR; otherwise
they go to a temporary directory that is removed. Paths are stored as given when
relative and as ~/... when under the home directory."""
    sp.add_argument("skill", metavar="SKILL", help="the skill file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="JSON", help="the summary file to write")
    sp.add_argument("--kinds", default=",".join(mutation_tests.MUTATIONS), metavar="K1,K2",
                    help=f"comma-separated mutation kinds (default {','.join(mutation_tests.MUTATIONS)})")
    sp.add_argument("--count", type=positive_int, default=6, metavar="N",
                    help="catchable atoms to mutate in every kind (default 6; all when fewer)")
    sp.add_argument("--seed", type=int, default=0, help="seed that picks the atoms (default 0)")
    sp.add_argument("--filler", metavar="FILE", help="text to bury atoms' lines under (kind bury)")
    sp.add_argument("--model", default=modelcall.SONNET,
                    help="model that rewrites lines for contradict and makes the --check-restated checks "
                         f"(default {modelcall.SONNET})")
    sp.add_argument("--check-restated", action="store_true",
                    help="ask --model whether each delete mutant still states its atom's rule, and "
                         "report the catch rate of those that do not")
    sp.add_argument("--keep", metavar="DIR", help="keep the mutants, their sidecars and all probe results here")
    sp.add_argument("--answerer", default=modelcall.HAIKU, help=f"probe answerer model (default {modelcall.HAIKU})")
    sp.add_argument("--judge", default=modelcall.SONNET, help=f"probe judge model (default {modelcall.SONNET})")
    sp.add_argument("--samples", type=positive_int, default=1, metavar="N",
                    help="answers per arm per atom; an arm passes by strict majority (default 1)")
    sp.add_argument("--scenarios", metavar="SCENARIOS_JSON",
                    help="probe with the scenarios from this file instead of the questions")
    sp.add_argument("--context", metavar="FILE", help="put this file's text before the answerer's system prompt")
    add_model_options(sp)
    sp.set_defaults(func=mutation_tests.cmd_mutation_test)

    sp = sub.add_parser("transcripts", help="grade real agent sessions against the atoms as rules",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Grade agent session logs against SKILL's atoms. Every session in use for the
skill is rendered (user and agent messages, tool calls and their results),
scrubbed (the repository path becomes ".", the home directory "~") and cut
into chunks; a judge reads each chunk with all the atoms at once and says, per
atom, whether a moment arose where its rule applied and, if so, whether the
agent followed it. No quasar or nebula history is needed.

Sources (--source NAME, repeatable; with none, every source is tried at its
default location and a missing location is skipped with a note):

  claude-code  *.jsonl and */subagents/agent-*.jsonl under
               ~/.claude/projects/<encoded repo>/, where <encoded repo> is the
               --repo directory's absolute, symlink-resolved path with every
               non-alphanumeric character turned into "-" (/work/my.repo
               becomes -work-my-repo). A subagent's agentType comes from
               its sibling agent-<id>.meta.json.
  codex        rollout-*.jsonl under ~/.codex/sessions/, kept only when the
               session_meta cwd is --repo or inside it.

--sessions PATH (repeatable) after a --source reads that source from PATH (a
directory searched as the default location is, or one session file) instead
of its default location, and turns off the cwd filter: you chose the files.

A session is in use when it loaded the skill: a Claude Code Skill call names
SKILL's frontmatter name (with or without a plugin: prefix), or it is a Claude
Code subagent whose agentType is that name (with or without a prefix), or for
Codex, which has no Skill tool or agent type, a tool or shell call names a path
ending <name>/SKILL.md; or when any --match TEXT occurs in a message, tool call
or tool result. A Codex custom agent is recognised only through --match.
Without a frontmatter name, the name is the folder of a SKILL.md, else the
file's stem. --since keeps session files modified on or after the date;
--max-sessions keeps the most recently modified sessions in use. No session in
use exits 1; an unknown source or a missing --sessions path exits 2.

A session's id is the first 12 hex characters of the sha256 of its file's path
relative to its source's location; no path is stored. Writes RESULTS_JSON:

  {"version": 1, "method": "transcripts", "skill": str, "skill_sha256": str,
   "atoms_file": str, "atoms_sha256": str, "judge": str, "sessions": int,
   "cost_usd": float,
   "atoms": [{"id": str, "applicable": int, "complied": int, "violated": int,
              "verdicts": [{"source": str, "session": str, "chunk": int,
                            "applicable": bool, "complied": bool | null,
                            "evidence": str}]}]}

Counts are over chunks; complied is null when not applicable; evidence is at
most 200 scrubbed characters, empty when not applicable. --chunks-out FILE also
writes the exact scrubbed text the judge saw, for a labeller to read:

  {"version": 1, "chunks": {"<session>/<chunk>": str}}

It holds session content, so keep it out of version control. Paths are stored
as given when relative and as ~/... when under the home directory. `report`
shows these results; `compare` refuses them."""
    sp.add_argument("skill", metavar="SKILL", help="the skill or agent prompt file the atoms were made from")
    sp.add_argument("--atoms", required=True, metavar="ATOMS_JSON", help="the atoms file from atomize")
    sp.add_argument("--out", required=True, metavar="RESULTS_JSON", help="the results file to write")
    sp.add_argument("--repo", default=".", metavar="DIR",
                    help="the repository whose sessions to read and whose path to scrub (default: the current "
                         "directory)")
    sp.add_argument("--source", dest="sources", action=SourceAction, metavar="NAME",
                    help=f"a session source: {', '.join(transcript_grading.READERS)} (repeatable; default: all)")
    sp.add_argument("--sessions", dest="sources", action=SessionsAction, metavar="PATH",
                    help="read the --source before it from this directory or file (repeatable)")
    sp.add_argument("--match", action="append", default=[], metavar="TEXT",
                    help="also count a session as in use when TEXT occurs in it (repeatable)")
    sp.add_argument("--since", type=iso_date, metavar="YYYY-MM-DD",
                    help="only session files modified on or after this date")
    sp.add_argument("--max-sessions", type=positive_int, metavar="N",
                    help="grade only the N most recently modified sessions in use")
    sp.add_argument("--chunks-out", metavar="FILE",
                    help="also write the scrubbed chunks the judge saw (keep it uncommitted)")
    sp.add_argument("--judge", default=modelcall.SONNET,
                    help=f"model that grades the chunks (default {modelcall.SONNET})")
    add_model_options(sp)
    sp.set_defaults(func=transcript_grading.cmd_transcripts)

    sp = sub.add_parser("judge-sample", help="draw a sample of the judge's verdicts for labelling",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = """\
Draw a reproducible sample of the judge's verdicts from a probe (question or
scenario) or transcripts results file into a labels file, so the judge can be
checked against labels given by a person or, with --labeler, by another model.
Each item carries what the judge saw:

  question     prompt: the atom's question; expected: its answer; given: the
               answer, with phrases that reveal a provided skill redacted as
               the judge saw them. Key <atom>/<arm>/<sample>.
  scenario     prompt: the situation; expected: the required action; given:
               the proposed action, redacted. Key <atom>/<arm>/<sample>.
  transcripts  prompt: the atom's question; expected: its answer; given: the
               chunk of session text the judge read, from --chunks (the file
               `transcripts --chunks-out` wrote). Key <atom>/<session>/<chunk>.

The sample is drawn by --seed and split as evenly as it can be: for probes
between the two arms, for transcripts between verdicts the judge found
applicable and the rest. With fewer verdicts than --count, all are taken. The
atoms file (and a scenario probe's scenarios file) named by the results must be
present and unchanged; a missing or stale one, a missing --chunks for
transcripts or a chunk it lacks, and results of any other method exit 2.
Writes LABELS_JSON:

  {"version": 1, "results_file": str, "results_sha256": str,
   "chunks_file": str | null, "method": str, "labeler": str | null,
   "fields": [str],
   "items": [{"key": str, "prompt": str, "expected": str, "given": str,
              "judge": {"<field>": bool | null},
              "label": {"<field>": bool | null}}]}

fields is ["lenient", "strict"] for probes and ["applicable", "complied"] for
transcripts, with the judge's meanings: lenient, the given answer gets the
general idea of the expected one right; strict, every concrete detail is
present and correct; applicable, a moment in the chunk called for the rule;
complied, the agent followed it there (null when not applicable).

To label by hand, read each item's prompt, expected and given without looking
at its judge verdicts, and set each label field to true or false (complied to
null where you set applicable to false); leave a field null to skip it. Then
run judge-agreement. With --labeler MODEL, the model fills in the labels
instead: it gets the judge's own grading instructions and each item's prompt,
expected and given, never the judge's verdict or reason. Paths are stored as
given when relative and as ~/... when under the home directory."""
    sp.add_argument("results", metavar="RESULTS_JSON", help="results written by probe or transcripts")
    sp.add_argument("--out", required=True, metavar="LABELS_JSON", help="the labels file to write")
    sp.add_argument("--chunks", metavar="CHUNKS_JSON",
                    help="the chunks file transcripts --chunks-out wrote (required for transcripts results)")
    sp.add_argument("--count", type=positive_int, default=30, metavar="N", help="items to draw (default 30)")
    sp.add_argument("--seed", type=int, default=0, metavar="S", help="the draw's random seed (default 0)")
    sp.add_argument("--labeler", metavar="MODEL",
                    help="fill in the labels with this model, blind to the judge's verdicts (default: leave "
                         "them null for a person)")
    add_model_options(sp)
    sp.set_defaults(func=results_kinds.cmd_judge_sample)

    sp = sub.add_parser("judge-agreement", help="report how often the judge agrees with the labels")
    sp.description = ("Report, for each field of a labels file written by judge-sample, how many items "
                      "were compared, the percent agreement between judge and label, Cohen's kappa and the "
                      "keys of the items where they disagree. Items with a null label are skipped and "
                      "counted. complied is compared only where both judge and label say applicable. "
                      "Kappa is undefined when the judge or the labels give one value throughout. With "
                      "--json, prints {\"<field>\": {\"labelled\": int, \"agreement\": float | null, "
                      "\"kappa\": float | null, \"disagreements\": [str]}}, where agreement is a fraction "
                      "from 0 to 1 and is null for a field with no compared item. Exits 2 when no item is "
                      "labelled or the file is malformed, else 0.")
    sp.add_argument("labels", metavar="LABELS_JSON", help="the labels file from judge-sample")
    sp.add_argument("--json", action="store_true", help="print the figures as JSON")
    sp.set_defaults(func=judge_check.cmd_judge_agreement)

    sp = sub.add_parser("tasks", help="run real tasks with an agent without and with the skill, and check them",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp.description = f"""\
Paired task evals: an agent with tools (claude -p) does each task of TASKS_JSON
in a fresh copy of its fixture directory, in every arm, --trials times; the
task's check command then decides whether the run passed. Needs only the tasks
file you write; no quasar or nebula history. This is the most expensive method:
every run is a full agent session, so the cost is about tasks x arms x trials
sessions of --model (`cost_usd` in the results says what it was; an unchanged
re-run is served from the cache for nothing).

Tasks file (directories relative to it):

  {{"version": 1, "tasks": [{{"id": str, "prompt": str, "fixture": "<dir>",
    "check": "<shell command run in the trial directory>",
    "check_files": "<dir copied in after the run, optional>",
    "protect": [<globs relative to the trial directory, optional>],
    "timeout": <check's seconds, optional, default {paired_tasks.DEFAULT_CHECK_TIMEOUT}>,
    "atoms": [<atom ids the task exercises, optional>]}}]}}

Write each prompt as an ordinary request from a colleague; never mention tests,
checks or evaluation. It is passed to the agent as given, on stdin.

Arms (--arms, comma-separated; NAME:PATH uses the skill file PATH instead of
SKILL, to compare versions; its label stores PATH as given when relative and
as ~/... under the home directory):

  without    nothing added
  installed  the skill copied to .claude/skills/<name>/SKILL.md in the copy
             (<name> from its frontmatter, else its folder for a SKILL.md,
             else its stem): discoverable, but the agent must choose to load it
  inline     the skill's text appended to the system prompt

A trial: the fixture is copied to a temporary directory named project-<hex>,
the arm is applied, the copy is made a git repository with one commit by
dev <dev@localhost> (your git config, signing and hooks ignored), and the agent
runs there with the task's prompt. The files the task's protect globs match are
hashed before and after the run; only then are check_files copied in (replacing
any same-named file the agent made) and the check run with the task's timeout.
Exit 0 passes; any other exit or a check timeout fails. A run that changed a
protected file fails with tampered: true, whatever the check would say. The
agent never sees the check: it lives outside the copy until the run ends.
Reaching --max-turns is not an error: the work is checked as it stands.

Isolation, the same in every arm, so your own setup (plugins, MCP servers,
memory, settings) can't reach any arm: --setting-sources project (which still
finds the copy's .claude/skills/), --strict-mcp-config with no servers,
CLAUDE_CODE_DISABLE_AUTO_MEMORY=1, --no-session-persistence and WebFetch and
WebSearch disallowed. The agent runs with --permission-mode bypassPermissions,
so it edits files and runs commands without asking (acceptEdits would deny
Bash under -p). That is safe enough because it works in a throwaway copy that
is removed afterwards; it is not a sandbox, though, and a Bash-capable agent
could still read or change files elsewhere on the disk.

A run that fails to finish (the CLI exits non-zero or reports an error, the
stream has no result, or the run passes --run-timeout) is errored: passed is
null, its scrubbed error is kept, it is not cached, and its cost counts when
the CLI reported one. pass@k and pass^k are over a task and arm's non-errored
runs (any passed; every one passed; null when all errored); the summary gives
the share of tasks where each is true, means over non-errored runs, and for
installed arms the share of runs where a Skill call named the skill or a Read
read its file (load_rate; null for other arms). Trials are cached by
everything that decides them. Writes RESULTS_JSON:

  {{"version": 1, "method": "tasks", "skill": str, "skill_sha256": str,
   "tasks_file": str, "tasks_sha256": str, "model": str, "trials": int,
   "cost_usd": float, "cost_usd_total": float, "arms": [str],
   "results": [{{"task": str, "arm": str,
                "runs": [{{"passed": bool | null, "tampered": bool,
                          "error": str | null, "cost_usd": float,
                          "cached": bool, "seconds": float,
                          "turns": int | null, "skill_loaded": bool | null}}],
                "pass_at_k": bool | null, "pass_hat_k": bool | null}}],
   "summary": {{"<arm>": {{"pass_at_k": float | null, "pass_hat_k": float | null,
                         "mean_cost_usd": float | null,
                         "mean_seconds": float | null,
                         "load_rate": float | null}}}}}}

cost_usd is what this run spent; cost_usd_total sums every run's original cost,
cached ones included. A malformed tasks file, an unknown arm or a missing skill
file exits 2. `report` shows these results; `compare` refuses them."""
    sp.add_argument("tasks", metavar="TASKS_JSON", help="the tasks file")
    sp.add_argument("--skill", required=True, metavar="SKILL", help="the skill or agent prompt file")
    sp.add_argument("--out", required=True, metavar="RESULTS_JSON", help="the results file to write")
    sp.add_argument("--arms", default="without,inline", metavar="ARM[:PATH],...",
                    help=f"arms to run: {', '.join(paired_tasks.TASK_ARMS)} (default without,inline)")
    sp.add_argument("--trials", type=positive_int, default=3, metavar="K", help="runs per task and arm (default 3)")
    sp.add_argument("--model", default=modelcall.SONNET, help=f"the agent's model (default {modelcall.SONNET})")
    sp.add_argument("--max-turns", type=positive_int, default=40, metavar="N",
                    help="the agent's turn limit, passed to claude --max-turns (default 40)")
    sp.add_argument("--run-timeout", type=positive_int, default=900, metavar="SECONDS",
                    help="seconds an agent run may take before it is stopped and counted as errored (default 900)")
    sp.add_argument("--cache", default=str(modelcall.default_cache_dir()), metavar="DIR",
                    help="run cache (default: $QUASAR_SKILLEVAL_CACHE or ~/.cache/quasar-skilleval)")
    sp.add_argument("--jobs", type=positive_int, default=2, metavar="N", help="trials to run in parallel (default 2)")
    sp.set_defaults(func=paired_tasks.cmd_tasks)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except common.InputError as e:
        print(f"error: {common.scrub(str(e))}", file=sys.stderr)
        return 2
    except (modelcall.ModelError, ValueError, OSError) as e:
        print(f"error: {common.scrub(str(e))}", file=sys.stderr)
        return 1
