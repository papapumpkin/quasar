# 2026-12-03: Does a stronger answerer change what a prompt eval finds?

**Answer: barely.** Haiku, Opus and Fable as the answerer marked the same atoms
redundant and ineffective in the run skill, apart from one atom. Haiku stays
the default answerer of `skilleval.py probe`.

## Question

`skilleval.py probe` asks a model (the answerer, Haiku by default) every
atom's question twice: without the prompt and with it. Each atom is then
redundant (known without the prompt), harmful, novel (taught by the prompt) or
ineffective (not learned even with the prompt). Those outcomes decide what may
be trimmed from a prompt.

Every quasar agent runs on the session model (`model: inherit`), not Haiku. A
stronger model might already know what Haiku doesn't, so atoms Haiku counts as
novel could be redundant for the agents that really read the prompt.

**Question:** does probing with a stronger answerer change which atoms count as
redundant or ineffective, and so what may be trimmed?

## Method

- **Prompt:** `skills/run/SKILL.md` at one commit (2,495 words), the same
  for every answerer.
- **Atoms:** the run skill's 41 atoms from `evals/skills/run/atoms.json`, the
  same for every answerer.
- **Answerers:** Haiku, Opus and Fable, one probe each.
- **Judge:** Sonnet for all three, grading each answer leniently and strictly.
- **Samples:** 3 per arm; an arm passes by a strict majority.
- **Decision rule:** by strict outcomes, as `quasar:skill-eval` decides.

## Result

Strict outcomes of the 41 atoms:

| answerer | redundant | harmful | novel | ineffective | cost |
| --- | --- | --- | --- | --- | --- |
| Haiku | 1 | 0 | 37 | 3 | $0.74 |
| Opus | 1 | 0 | 37 | 3 | $4.97 |
| Fable | 1 | 0 | 36 | 4 | $7.96 |

- The same atom was redundant for all three answerers: a27.
- The same three atoms were ineffective for all three: a11, a12 and a15.
- Only a39 differed: novel for Haiku and Opus, ineffective for Fable.
- Leniently, the stronger answerers knew a little more of the general idea:
  3 atoms redundant for Haiku, 5 each for Opus and Fable. No lenient outcome
  was harmful or ineffective for any answerer.

## Conclusion

- The answerer barely matters for quasar's prompts. Almost everything they
  teach is specific to quasar (its commands, files and rules), which no model
  knows without the prompt, however strong.
- A stronger answerer would trim nothing more: under strict grading, no
  atom besides a27 became redundant.
- Haiku stays the default. Opus costs about 7 times as much and Fable about
  11 times, and neither found anything new.

## Known limits

- One prompt only. A prompt teaching general practice rather than quasar's
  own rules could show a bigger difference.
- One probe per answerer, so the counts are one draw each.
- A single atom flipping between novel and ineffective (a39) is within
  sampling noise at 3 samples.

## How to rerun

Probe the same prompt and atoms with another answerer, writing to a file
outside the eval folder so the stored `results.json` stays as it is:

```sh
python3 scripts/skilleval.py probe skills/run/SKILL.md \
  --atoms evals/skills/run/atoms.json --out run-opus.json \
  --samples 3 --answerer opus
```

Use `--answerer fable` for Fable, or leave `--answerer` out for Haiku. Each
probe calls `claude`; costs are about those in the table above.
