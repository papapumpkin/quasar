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

Every probe and the five atom sets re-made on 2026-12-09 (nebula, nebula-format,
run, reviewer, audit) used the default models: Sonnet
(`us.anthropic.claude-sonnet-5-5`) atomizes and judges, Haiku
(`us.anthropic.claude-haiku-5-5`) answers. The other five atom sets (show,
coder, spec-reviewer, auditor, verifier) were made on 2026-12-02 and 2026-12-03
with the same commands through the `sonnet` alias (then an older Sonnet), from
each file as it was then (`skill_text` in `atoms.json`), and are kept as they
are. `--draw` is 0 unless shown. All commands are run from the repository root.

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
first attempt of 2026-12-02 left "## 4. Fixing a spec defect" without an atom,
so `--count 40 --draw 2` was used, and the re-atomize of 2026-12-09 kept that
count and draw. Every set kept here covers every `##` section of its file and
the text before the first heading; each of the five sets re-made on 2026-12-09
did so at the draw shown, so no draw was discarded.

## Results

The baseline of 2026-12-09 (see "Re-baseline" below). Counts are redundant /
harmful / novel / ineffective. Cost is `atoms.json` `cost_usd` +
`results-baseline.json` `cost_usd`, as recorded; for the five kept atom sets the
atomize cost is the one recorded on 2026-12-02 or 2026-12-03. Every
`results.json` is a copy of its `results-baseline.json`, so `compare` finds no
regressions, and no target has a `waivers.json`.

| target | file | words | atoms | strict | lenient | cost |
| --- | --- | ---: | ---: | --- | --- | --- |
| nebula | `skills/nebula/SKILL.md` | 3532 | 31 | 1 / 0 / 29 / 1 | 7 / 0 / 24 / 0 | $0.1811 + $0.7332 = $0.9143 |
| nebula-format | `skills/nebula/FORMAT.md` | 3020 | 39 | 2 / 0 / 35 / 2 | 9 / 0 / 30 / 0 | $0.2086 + $0.8681 = $1.0768 |
| run | `skills/run/SKILL.md` | 3484 | 48 | 0 / 0 / 45 / 3 | 4 / 0 / 44 / 0 | $0.2625 + $1.0881 = $1.3506 |
| show | `skills/show/SKILL.md` | 1328 | 26 | 1 / 0 / 21 / 4 | 7 / 0 / 19 / 0 | $0.1548 + $0.5618 = $0.7167 |
| coder | `agents/coder.md` | 1802 | 27 | 1 / 0 / 23 / 3 | 11 / 0 / 16 / 0 | $0.1632 + $0.6486 = $0.8119 |
| reviewer | `agents/reviewer.md` | 2053 | 28 | 1 / 0 / 25 / 2 | 5 / 0 / 23 / 0 | $0.1537 + $0.6464 = $0.8000 |
| spec-reviewer | `agents/spec-reviewer.md` | 1227 | 25 | 1 / 0 / 24 / 0 | 12 / 0 / 13 / 0 | $0.1511 + $0.6006 = $0.7517 |
| audit | `skills/audit/SKILL.md` | 1199 | 26 | 0 / 0 / 26 / 0 | 2 / 0 / 24 / 0 | $0.1345 + $0.5610 = $0.6956 |
| auditor | `agents/auditor.md` | 1484 | 25 | 8 / 0 / 16 / 1 | 17 / 0 / 8 / 0 | $0.1679 + $0.5949 = $0.7628 |
| verifier | `agents/verifier.md` | 1004 | 26 | 7 / 0 / 18 / 1 | 19 / 0 / 6 / 1 | $0.1572 + $0.5847 = $0.7420 |
| **total** | | 20133 | 301 | 22 / 0 / 262 / 17 | 93 / 0 / 207 / 1 | $8.6224 |

Later edits to a prompt are probed into `<target>/results.json` with
`python3 scripts/skilleval.py probe <file> --atoms evals/skills/<target>/atoms.json --out evals/skills/<target>/results.json --samples 3`
and compared with the baseline; `<target>/changes.md` records each one.

## Re-baseline (2026-12-09)

Every target was re-baselined, for three reasons:

- **Alias remapping.** skill-eval's defaults were the aliases `haiku` and
  `sonnet`, and on the machine that ran the probes, managed settings mapped
  `haiku`, `sonnet` and `opus` all to Opus on Bedrock. Every probe from
  about 14:56 on 2026-12-08 was answered and judged by Opus, including the
  committed `results.json` of coder, reviewer, spec-reviewer, auditor,
  verifier, audit and run. The defaults are now the explicit ids
  `us.anthropic.claude-haiku-5-5` (answerer) and
  `us.anthropic.claude-sonnet-5-5` (atomizer and judge), which settings can't
  remap.
- **Older model versions.** On the pinned ids, a probe of show differed from its
  2026-12-03 result on 5 of 26 atoms, and nebula and nebula-format on 7 of 27
  and 10 of 38, against about 2 for same-model noise; leniently, the without
  arm passes 111 of 287 atoms where the 2026-12-02/03 baselines passed 84. The
  old baselines were made on older model versions, so no old result is
  comparable with a new one.
- **Stale atoms.** Some expected answers described text that was later removed
  on purpose, so they showed false regressions that were waived: audit a11;
  reviewer a11 and a20; run a06, a07, a13, a14, a17 and a34; nebula a01, a15
  and a18; nebula-format a01 and a14. Those five targets were atomized again
  from their current files with the command above (same `--count` and
  `--draw`); each new set covers every section at that draw.

The other five targets keep their atoms and were only probed again. Before
anything changed, the seven Opus-era targets were probed on the pinned ids with
the same prompts and atoms as their Opus `results.json`. Haiku with the prompt
passes 169 of their 196 atoms strictly where Opus passed 181, and
leniently 186 where Opus passed 188; with no prompt it passes 19 strict and 80
lenient atoms against Opus's 32 and 105. So the prompts teach Haiku more of the
general ideas (lenient novel 107 against 83) but about as many exact details
(strict novel 150 against 149). Every `waivers.json` was deleted: they worked
around stale atoms or Opus-era runs, and each `results.json` now equals its
baseline.

The re-baseline cost $10.9186, all fresh calls: $0.0617 to check that both ids
resolve to Haiku 5.5 and Sonnet 5.5, $0.9404 to atomize five targets, $4.5680
for the seven Opus-comparison probes (four of them, coder, spec-reviewer,
auditor and verifier, are the baselines; the README probe command replays them
from the cache), $3.8968 for the five new-atom baselines, and $1.4517 to probe the
old nebula and nebula-format atoms for the drift comparison. The calibration
probe of show, $0.5618 and reused as its baseline, was run before this and is
not in that sum.

## Cost of the first baseline (2026-12-02 and 2026-12-03)

The first baseline cost $8.66 in total: $1.31 for atomize and $7.35 for probe.
Every call was fresh and no draw was discarded. A first attempt spent $13.42
before it was thrown away, because its calls also saw Claude Code's own
context: the user's auto-memory, the working directory and its git status.
That money is counted separately, and none of its files or cache entries are
used here. The audit, auditor and verifier targets were added later, by the
audit-skill nebula, for $3.12: $0.49 for atomize and $2.64 for probe. Those
baselines, and the trim-prompts results that were compared with them, were
replaced on 2026-12-09; their numbers are no longer kept here, and each
target's `changes.md` records what the trims changed.
