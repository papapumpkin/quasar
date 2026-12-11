"""Skill evaluation: measure what a skill teaches a model, atom by atom.

A skill file is split into atoms (one idea each, as a question and the answer
the skill implies). Later stages ask a small model each question without and
with the skill in context and judge both answers, so every atom is classified
as redundant, harmful, novel or ineffective (or nonspecific, when a placebo
document in a third arm teaches it too). When an edit seems to lose an atom,
re-sampling asks it again with fresh samples of both files, to tell a sampling
flip from a real loss. Atoms can also be asked as
scenarios: a moment in an agent's work where the atom's rule should apply,
judged by the action the model proposes. Mutation tests check the eval itself:
they break an atom's lines on purpose and count how often a probe notices.
Transcript grading turns the atoms into a rubric for real work: it judges agent
session logs (Claude Code, Codex) for where each rule applied and was followed.
The judge check samples the judge's verdicts for a person or a stronger model to
label, and reports how often the judge agrees with the labels.
Paired task evals measure the skill at work: an agent with tools does real tasks in
copies of a fixture repository, without and with the skill, and a command checks
each result.

Models are called through the Claude Code CLI in print mode (`claude -p`), and
every call is cached on disk. Only the Python standard library is used. Run
`skilleval.py --help` for commands.
"""
