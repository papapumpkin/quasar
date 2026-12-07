"""Moonshot nebulas: what the planner, run and dream skills, FORMAT.md and the
README must say for an opt-in moonshot to be planned, judged and distilled.

Run: python3 -m unittest -v tests/test_moonshot_docs.py (also picked up by discovery).
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PLANNER = "skills/nebula/SKILL.md"
RUN_SKILL = "skills/run/SKILL.md"
DREAM_SKILL = "skills/dream/SKILL.md"
FORMAT = "skills/nebula/FORMAT.md"
README = "README.md"


def flat(text: str) -> str:
    """text with every run of whitespace, line breaks included, made one space."""
    return " ".join(text.split())


def section(rel: str, heading: str) -> str:
    """The text under the heading `heading` (with its #s), up to the next heading of its level."""
    text = (ROOT / rel).read_text()
    level = heading.split(" ")[0]
    start = text.index("\n" + heading + "\n") + len(heading) + 2
    rest = re.search(rf"^{re.escape(level)} ", text[start:], re.M)
    return text[start:start + rest.start()] if rest else text[start:]


def rule(body: str, name: str) -> str:
    """The flattened bullet of body that starts with `- **<name>`."""
    for bullet in re.split(r"\n(?=- )", body):
        if bullet.startswith(f"- **{name}"):
            return flat(bullet)
    raise AssertionError(f"{PLANNER}: 'Moonshot nebulas' has no rule starting '**{name}'")


class MoonshotSectionTests(unittest.TestCase):

    body = section(PLANNER, "## Moonshot nebulas")

    def needs(self, text: str, needles: list[str], where: str) -> None:
        for needle in needles:
            self.assertIn(needle, text, f"{PLANNER}: {where} must say {needle!r}")

    def test_section_follows_hardening(self):
        headings = [line for line in (ROOT / PLANNER).read_text().splitlines()
                    if line.startswith("## ")]
        self.assertIn("## Moonshot nebulas", headings)
        self.assertEqual(headings.index("## Moonshot nebulas"),
                         headings.index("## Hardening nebulas") + 1,
                         f"{PLANNER}: put 'Moonshot nebulas' right after 'Hardening nebulas'")

    def test_opt_in(self):
        self.needs(rule(self.body, "Opt-in"),
                   ["only when the user asks for a moonshot", "Never plan one unasked",
                    "normal nebulas stay as they are"], "the opt-in rule")

    def test_stars_and_moon(self):
        text = rule(self.body, "Stars and moon")
        self.needs(text, ["`I<n>`", "`## Ideas`", "`Try:` line", "the user's words",
                          "perfectly reasonable", "**target** (the stars)",
                          "**floor** (the moon)", "a target that sounds reasonable is too small",
                          "Aiming for 100x and reaching 5x is a success when 5x is past the floor",
                          "Record the starting idea, the target and the floor in Decisions"],
                   "the stars-and-moon rule")

    def test_name_and_request_source(self):
        self.needs(rule(self.body, "Name"),
                   ["`<slug>-moonshot`", "`idea I<n>`", "retires the idea", "the user's words"],
                   "the name rule")

    def test_measure_first(self):
        self.needs(rule(self.body, "Measure first"),
                   ["a command that prints the measurement", "the first phase builds it",
                    "it lands", "general-purpose and reusable", "keep it",
                    "Its proof prints the current number"], "the measure-first rule")

    def test_attempt_is_lands_false_and_licensed(self):
        self.needs(rule(self.body, "The attempt"),
                   ["`lands: false`", "`depends_on`", "explicitly licenses boldness",
                    "throw away existing designs", "add dependencies", "nothing it writes is merged",
                    "keep pushing toward the target after the floor is passed"],
                   "the attempt rule")

    def test_three_stop_rules_and_the_committed_log(self):
        self.needs(rule(self.body, "Where to stop"),
                   ["(1) the target is reached", "(2) past the floor, gains stalled",
                    "three approaches in a row", "10% by default", "(3) a wall-time budget",
                    "8 hours by default", "committed on the attempt's branch", "`moonshot-log.md`",
                    "outside the frozen paths", "stops at the first rule that applies",
                    "The proof prints that log and the stop rule",
                    "below the floor it is a spec defect", "stop on the rules"],
                   "the stop rules")

    def test_done_when_includes_the_no_gaming_criterion(self):
        text = rule(self.body, "Done when")
        self.needs(text, ["reached the target", "at least the floor",
                          "stop rule (2) or (3) was met", "reads the log in the diff",
                          "the guard holds", "the gain is real", "detecting the measurement",
                          "special-casing its inputs",
                          "doing less work than the measurement assumes",
                          "The reviewer reads the diff for this"], "the attempt's Done when")

    def test_proof_is_two_commands_before_and_after(self):
        text = rule(self.body, "Proof")
        self.needs(text, ["Two commands", "Files carry over between commands",
                          "the nebula's `timeout:`", "at most 900 seconds in the sandbox",
                          '`git worktree add --detach "$(mktemp -d)/start" "$QUASAR_PHASE_START"`',
                          "outside the checkout", "running the repository's setup there first",
                          "removes that worktree again",
                          '`"$(git rev-parse --git-dir)/moonshot-before"`', "outside the work tree",
                          "on `HEAD`", "target, floor, before, after and the ratio",
                          "`floor pass` only when after is at least the floor",
                          "exits nonzero below the floor", "the committed log and the stop rule"],
                   "the proof rule")

    def test_guard_is_behavioural(self):
        self.needs(rule(self.body, "Guard"),
                   ["behaviour the repository relies on", "public interfaces",
                    "end-to-end results", "not internals",
                    "freezing internal tests would forbid the attempt"], "the guard rule")

    def test_frozen_judge(self):
        self.needs(rule(self.body, "Frozen judge"),
                   ['`git diff --quiet "$QUASAR_PHASE_START" HEAD -- <paths>`',
                    "the measurement and of the guard's tests",
                    "can't change what judges it", "not the base",
                    "Changing the measurement is a separate phase or nebula"],
                   "the frozen-judge rule")

    def test_sandbox_proof_labels_and_what_the_host_vouches_for(self):
        self.needs(rule(self.body, "Sandbox"),
                   ["sandbox runtime", "fresh guest the coder never touched",
                    "start commit quasar supplies", "could in principle tamper",
                    "every phase declares `proof_labels`", "`verify` refuses a phase without them",
                    "`[measured]`", "`measured pass`", "`[floor]`",
                    "Only `<label> pass` rows and exit statuses reach the host",
                    "**what the host vouches for is that the floor was reached, measured in "
                    "a guest the coder never touched**",
                    "the coder's own report",
                    "`git show quasar-phases/<name>/<phase>:moonshot-log.md`",
                    "say so wherever they are quoted"],
                   "the sandbox rule")

    def test_below_the_floor_is_a_spec_defect(self):
        self.needs(rule(self.body, "Below the floor"),
                   ["spec defect with the best number reached", "lower the floor or stop",
                    "Fixing a spec defect", "in Decisions", "never by touching the frozen paths"],
                   "the below-the-floor rule")

    def test_distill_quotes_what_its_coders_need(self):
        self.needs(rule(self.body, "Distill"),
                   ["`<name>-distill`", "when the user asks", "quotes the user's ask",
                    "On the host", "`quasar-phases/<name>/<phase>`", "`git diff <start>..<branch>`",
                    "`start_sha` from `quasar status <name> --json`", "`proofs/<phase>.md`",
                    "Context then quotes what its coder needs",
                    "Coders don't read the attempt's branch themselves",
                    "a sandboxed coder has no host refs", "ports one win",
                    "the same `$QUASAR_PHASE_START` method", "the guard and frozen check as checks",
                    "`quasar experiment`", "decision rule written in Decisions before any data",
                    "Don't run `quasar clean --all` on the moonshot until the distill has run"],
                   "the distill rule")

    def test_pr_shape_carries_the_attempts_proof(self):
        self.needs(rule(self.body, "PR shape"),
                   ["`single` when a measurement phase lands", "`none` when nothing lands",
                    "the PR body carries the attempt's proof", "`quasar summary`",
                    "existence proof", "the log must hold nothing private", "usually `stacked`"],
                   "the PR shape rule")

    def test_names_no_lesson_id(self):
        found = re.findall(r"\b[LW]\d", self.body)
        self.assertFalse(found, f"{PLANNER}: 'Moonshot nebulas' must name no lesson id; found {found}")


class MoonshotRunAndDreamTests(unittest.TestCase):

    dream_step = flat(section(RUN_SKILL, "## 7. Dream and harden"))
    pull_requests = flat(section(RUN_SKILL, "## 6. Pull requests"))

    def test_run_skill_skips_hardening_after_a_moonshot(self):
        decide = next(line for line in re.split(r" (?=\d\. \*\*)", self.dream_step)
                      if line.startswith("2. **Decide whether to harden"))
        for needle in ("ends in `-moonshot`", "throwaway attempt",
                       "A `-distill` nebula hardens as normal"):
            self.assertIn(needle, decide, f"{RUN_SKILL}: section 7 step 2 must say {needle!r}")

    def test_run_skill_reports_the_attempt_and_offers_the_distill(self):
        for needle in ("for a `-moonshot` nebula", "its target, its floor, the number reached",
                       "which stop rule ended it", "the attempt's committed log",
                       "which numbers the host verified", "Offer to plan the distill",
                       "`<name>-distill`", "`quasar:nebula` skill (never plan it)",
                       "keep the moonshot's branches (no `quasar clean --all`) until the distill "
                       "has run"):
            self.assertIn(needle, self.dream_step, f"{RUN_SKILL}: section 7 step 4 must say {needle!r}")

    def test_pr_none_names_the_attempts_branch(self):
        for needle in ("every phase is in `not_landed`", "`lands: false` attempt",
                       "the nebula branch holds nothing new",
                       "name each `not_landed` phase's branch",
                       "keep it until the distill runs"):
            self.assertIn(needle, self.pull_requests,
                          f"{RUN_SKILL}: section 6's `none` final message must say {needle!r}")

    def test_try_ideas_can_be_taken_as_a_moonshot(self):
        for rel, text in ((RUN_SKILL, self.dream_step), (DREAM_SKILL, flat(section(DREAM_SKILL, "## Dream")))):
            self.assertIn("can also be taken as a moonshot", text,
                          f"{rel}: say a `Try:` idea can also be taken as a moonshot")
            self.assertIn("never plan or start one", text,
                          f"{rel}: offer it, never plan or start one")


class MoonshotFormatAndReadmeTests(unittest.TestCase):

    def test_format_names_the_idea_source(self):
        request = flat(section(FORMAT, "### Request"))
        for needle in ("`(2026-12-02, idea I3)`", "`## Ideas`", "`idea I<n>` source",
                       "retire that idea"):
            self.assertIn(needle, request, f"{FORMAT}: 'Request' must say {needle!r}")

    def test_readme_has_moonshots_beside_dreaming(self):
        headings = [line for line in (ROOT / README).read_text().splitlines()
                    if line.startswith("## ")]
        self.assertEqual(headings.index("## Moonshots"), headings.index("## Dreaming") + 1,
                         f"{README}: put '## Moonshots' right after '## Dreaming'")
        text = flat(section(README, "## Moonshots"))
        for needle in ("opt-in", "the stars", "the moon", "aiming for 100x and getting 5x",
                       "`$QUASAR_PHASE_START`", "sandboxed", "can't influence",
                       "existence proof", "`lands: false`", "`<name>-distill`"):
            self.assertIn(needle, text, f"{README}: 'Moonshots' must say {needle!r}")


if __name__ == "__main__":
    unittest.main()
