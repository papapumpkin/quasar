# Skill eval baseline

These files measure what each of quasar's own prompts teaches a model. For each
target, `atoms.json` is a permanent eval set made by `scripts/skilleval.py
atomize`: about 25–40 question and expected-answer pairs taken from the prompt,
each pointing at the lines it came from. `results-baseline.json` is the
`probe` run on the prompt as it was when the baseline was taken. Haiku answered
every question three times without the prompt and three times with it, and
Sonnet graded each answer leniently and strictly. Every atom then gets an
outcome per mode: `redundant` (the model already knew it), `harmful` (the
prompt made it worse), `novel` (the prompt teaches it) or `ineffective` (the
prompt fails to teach it). Later edits to a prompt are probed against the same
atoms and compared with this baseline (`skilleval.py compare`), so a trim can't
silently lose something the prompt used to teach. Atom sets are never edited by
hand: each one is reproduced by the command below, through the model-call cache
or as a fresh draw.

## Commands

All commands were run from the repository root with the default models: Sonnet
(`us.anthropic.claude-sonnet-5-5`) atomizes and judges, Haiku
(`us.anthropic.claude-haiku-5-5`) answers. `--draw` is 0 unless shown.

| target | atomize | probe |
| --- | --- | --- |
| nebula | `python3 scripts/skilleval.py atomize skills/nebula/SKILL.md --out evals/skills/nebula --count 25` | `python3 scripts/skilleval.py probe skills/nebula/SKILL.md --atoms evals/skills/nebula/atoms.json --out evals/skills/nebula/results-baseline.json --samples 3` |
| nebula-format | `python3 scripts/skilleval.py atomize skills/nebula/FORMAT.md --out evals/skills/nebula-format --count 35` | `python3 scripts/skilleval.py probe skills/nebula/FORMAT.md --atoms evals/skills/nebula-format/atoms.json --out evals/skills/nebula-format/results-baseline.json --samples 3` |
| run | `python3 scripts/skilleval.py atomize skills/run/SKILL.md --out evals/skills/run --count 40 --draw 2` | `python3 scripts/skilleval.py probe skills/run/SKILL.md --atoms evals/skills/run/atoms.json --out evals/skills/run/results-baseline.json --samples 3` |
| show | `python3 scripts/skilleval.py atomize skills/show/SKILL.md --out evals/skills/show --count 25` | `python3 scripts/skilleval.py probe skills/show/SKILL.md --atoms evals/skills/show/atoms.json --out evals/skills/show/results-baseline.json --samples 3` |
| coder | `python3 scripts/skilleval.py atomize agents/coder.md --out evals/skills/coder --count 25` | `python3 scripts/skilleval.py probe agents/coder.md --atoms evals/skills/coder/atoms.json --out evals/skills/coder/results-baseline.json --samples 3` |
| reviewer | `python3 scripts/skilleval.py atomize agents/reviewer.md --out evals/skills/reviewer --count 25` | `python3 scripts/skilleval.py probe agents/reviewer.md --atoms evals/skills/reviewer/atoms.json --out evals/skills/reviewer/results-baseline.json --samples 3` |
| spec-reviewer | `python3 scripts/skilleval.py atomize agents/spec-reviewer.md --out evals/skills/spec-reviewer --count 25` | `python3 scripts/skilleval.py probe agents/spec-reviewer.md --atoms evals/skills/spec-reviewer/atoms.json --out evals/skills/spec-reviewer/results-baseline.json --samples 3` |
| audit | `python3 scripts/skilleval.py atomize skills/audit/SKILL.md --out evals/skills/audit --count 25` | `python3 scripts/skilleval.py probe skills/audit/SKILL.md --atoms evals/skills/audit/atoms.json --out evals/skills/audit/results-baseline.json --samples 3` |
| auditor | `python3 scripts/skilleval.py atomize agents/auditor.md --out evals/skills/auditor --count 25` | `python3 scripts/skilleval.py probe agents/auditor.md --atoms evals/skills/auditor/atoms.json --out evals/skills/auditor/results-baseline.json --samples 3` |
| verifier | `python3 scripts/skilleval.py atomize agents/verifier.md --out evals/skills/verifier --count 25` | `python3 scripts/skilleval.py probe agents/verifier.md --atoms evals/skills/verifier/atoms.json --out evals/skills/verifier/results-baseline.json --samples 3` |

FORMAT.md is the longest of these files and covers many topics, so it got
`--count 35`. For run, draws 0 (`--count 25`) and 1 (`--count 30`) in the
first, discarded attempt (see Cost) left "## 4. Fixing a spec defect" without an
atom, so `--count 40 --draw 2` was used. Every set kept here covers every `##`
section of its file, and the text before the first heading. No section is
uncovered.

## Results

Counts are redundant / harmful / novel / ineffective. Cost is `atoms.json`
`cost_usd` + `results-baseline.json` `cost_usd`, as recorded.

| target | file | words | atoms | strict | lenient | cost |
| --- | --- | ---: | ---: | --- | --- | --- |
| nebula | `skills/nebula/SKILL.md` | 1519 | 27 | 0 / 0 / 26 / 1 | 5 / 0 / 22 / 0 | $0.1749 + $0.9132 = $1.0882 |
| nebula-format | `skills/nebula/FORMAT.md` | 1803 | 38 | 3 / 0 / 32 / 3 | 11 / 0 / 27 / 0 | $0.2284 + $1.2923 = $1.5207 |
| run | `skills/run/SKILL.md` | 2126 | 41 | 1 / 0 / 40 / 0 | 3 / 0 / 38 / 0 | $0.2579 + $1.4208 = $1.6787 |
| show | `skills/show/SKILL.md` | 867 | 26 | 1 / 0 / 25 / 0 | 3 / 0 / 23 / 0 | $0.1548 + $0.8470 = $1.0019 |
| coder | `agents/coder.md` | 918 | 27 | 2 / 0 / 24 / 1 | 8 / 0 / 19 / 0 | $0.1632 + $0.9896 = $1.1529 |
| reviewer | `agents/reviewer.md` | 981 | 27 | 5 / 0 / 22 / 0 | 8 / 0 / 19 / 0 | $0.1750 + $0.9462 = $1.1212 |
| spec-reviewer | `agents/spec-reviewer.md` | 659 | 25 | 1 / 0 / 24 / 0 | 11 / 0 / 14 / 0 | $0.1511 + $0.9418 = $1.0929 |
| audit | `skills/audit/SKILL.md` | 988 | 25 | 0 / 0 / 25 / 0 | 2 / 0 / 23 / 0 | $0.1619 + $0.8411 = $1.0031 |
| auditor | `agents/auditor.md` | 974 | 25 | 7 / 0 / 18 / 0 | 18 / 0 / 7 / 0 | $0.1679 + $0.9096 = $1.0775 |
| verifier | `agents/verifier.md` | 722 | 26 | 5 / 0 / 21 / 0 | 15 / 0 / 11 / 0 | $0.1572 + $0.8868 = $1.0440 |
| **total** | | 11557 | 287 | 25 / 0 / 257 / 5 | 84 / 0 / 203 / 0 | $11.7810 |

## Cost

This baseline cost $8.66 in total: the sum of the fourteen printed `cost $...`
lines, $1.31 for atomize and $7.35 for probe. Every call was fresh and no draw
was discarded. A first attempt spent $13.42 before it was thrown away, because
its calls also saw Claude Code's own context: the user's auto-memory, the
working directory and its git status. That money is counted separately, and
none of its files or cache entries are used here.

The audit, auditor and verifier targets were added later, by the audit-skill
nebula, for $3.12: six fresh calls, $0.49 for atomize and $2.64 for probe. A
first probe attempt hit the account's usage limit before any call was answered,
so it cost nothing and left no files.

## After trim-prompts

Each prompt was edited by its baseline (see `<target>/changes.md`) and probed
again against the same atoms into `<target>/results.json`, with
`python3 scripts/skilleval.py probe <file> --atoms evals/skills/<target>/atoms.json --out evals/skills/<target>/results.json --samples 3`.
Words, samples, counts and cost are copied from each `results.json`. Counts are
redundant / harmful / novel / ineffective. Cost is the last probe's cost only:
a file that didn't change since its last probe was answered from the cache and
shows $0.0000.

| target | words | samples | strict | lenient | waivers | cost |
| --- | ---: | ---: | --- | --- | ---: | ---: |
| nebula | 1529 | 3 | 0 / 0 / 27 / 0 | 5 / 0 / 22 / 0 | 0 | $0.4376 |
| nebula-format | 1791 | 3 | 3 / 0 / 34 / 1 | 11 / 0 / 27 / 0 | 0 | $0.5924 |
| run | 2126 | 3 | 1 / 0 / 40 / 0 | 3 / 0 / 38 / 0 | 0 | $0.0000 |
| show | 867 | 3 | 1 / 0 / 25 / 0 | 3 / 0 / 23 / 0 | 0 | $0.0000 |
| coder | 924 | 3 | 2 / 0 / 24 / 1 | 8 / 0 / 19 / 0 | 0 | $0.0000 |
| reviewer | 965 | 3 | 5 / 0 / 22 / 0 | 8 / 0 / 19 / 0 | 0 | $0.4599 |
| spec-reviewer | 659 | 3 | 1 / 0 / 24 / 0 | 11 / 0 / 14 / 0 | 0 | $0.0000 |
| **total** | 8861 | | 13 / 0 / 196 / 2 | 49 / 0 / 162 / 0 | 0 | $1.4900 |

All the probes in this phase cost $2.41: the four in the table plus $0.4587
and $0.4590 for two wordings of the coder's proof rule. The first of those two
is the one committed, so its last probe came from the cache. No regressions and
no harmful atoms. Strict ineffective atoms fell from 5 to 2; `changes.md`
explains the two that remain (nebula-format a05, coder a19).
