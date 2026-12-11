"""The dreamer's prompts: what agents/dreamer.md, skills/dream/SKILL.md and the
planner must say for the learning loop to work.

Run: python3 -m unittest -v tests/test_dream_docs.py (also picked up by discovery).
"""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from quasar_core import spectext  # noqa: E402

DREAMER = "agents/dreamer.md"
DREAM_SKILL = "skills/dream/SKILL.md"
PLANNER = "skills/nebula/SKILL.md"
RUN_SKILL = "skills/run/SKILL.md"

# Text only Claude Code understands. The dreamer is given two paths and must work
# from any coding agent.
BANNED = ["${CLAUDE_PLUGIN_ROOT}", "subagent", "Agent tool", "Task tool", "SendMessage",
          "/quasar:"]

DREAM_BLOCK = """\
DREAM
Lessons: <one line: entries added, promoted, merged and retired by id, or "no changes">
Harden:
- <the recurring mistake, one sentence> | layer: <api|check|guidance> | where: <file or area> | evidence: <nebula> <phase> round <N>; <nebula> <phase> round <N>
Try:
- I<n> | <the hypothesis, one sentence> | compare: <the variants an experiment would run> | evidence: <what in the record suggests it>
Notes: <one line, or "none">
"""


def frontmatter(rel: str) -> tuple[dict, str]:
    return spectext.parse_frontmatter((ROOT / rel).read_text())


class DreamerAgentTests(unittest.TestCase):

    def test_frontmatter(self):
        meta, _ = frontmatter(DREAMER)
        self.assertEqual(meta.get("name"), "dreamer", f"{DREAMER}: set 'name: dreamer'")
        self.assertEqual(meta.get("tools"), "Read, Grep, Glob, Bash, Write",
                         f"{DREAMER}: set 'tools: Read, Grep, Glob, Bash, Write'")
        self.assertEqual(meta.get("model"), "inherit", f"{DREAMER}: set 'model: inherit'")
        description = str(meta.get("description", ""))
        for skill in ("quasar:run skill", "quasar:dream skill"):
            self.assertIn(skill, description,
                          f"{DREAMER}: the description must say it is spawned by {skill}")

    def test_names_the_commands_it_runs(self):
        _, body = frontmatter(DREAMER)
        for text in ("signals", "lessons --all", "lessons --check", "lessons --path"):
            self.assertIn(text, body, f"{DREAMER}: the instructions must name `quasar {text}`")

    def test_report_block(self):
        _, body = frontmatter(DREAMER)
        for text in ("DREAM", "Lessons:", "Harden:", "Try:", "Notes:", "- none"):
            self.assertIn(text, body, f"{DREAMER}: the report must contain {text!r}")
        self.assertIn(DREAM_BLOCK, body, (
            f"{DREAMER}: the DREAM block must be exactly the one in the dreamer phase's "
            "Contracts, which the quasar:run and quasar:dream skills read:\n" + DREAM_BLOCK))

    def test_works_outside_claude_code(self):
        _, body = frontmatter(DREAMER)
        found = [b for b in BANNED if b in body]
        self.assertFalse(found, (
            f"{DREAMER}: the body names {', '.join(found)}, which only Claude Code knows. "
            "Fix: refer to the paths the dreamer is given ('the path to quasar.py') and to "
            "plain actions, so any coding agent can follow it."))


class DreamSkillTests(unittest.TestCase):

    def test_frontmatter(self):
        meta, body = frontmatter(DREAM_SKILL)
        self.assertEqual(meta.get("name"), "dream", f"{DREAM_SKILL}: set 'name: dream'")
        self.assertIn("lessons", str(meta.get("description", "")),
                      f"{DREAM_SKILL}: the description must trigger on showing or updating lessons")
        self.assertIn("`dreamer` agent with fresh context", body,
                      f"{DREAM_SKILL}: it must spawn a `dreamer` agent with fresh context")
        self.assertIn("quasar lessons --all", body,
                      f"{DREAM_SKILL}: showing the lessons runs `quasar lessons --all`")


class PlannerTests(unittest.TestCase):

    def test_planner_uses_lessons_and_findings(self):
        text = (ROOT / PLANNER).read_text()
        for needle in ("quasar lessons", "quasar findings", "Applied lesson"):
            self.assertIn(needle, text, f"{PLANNER}: step 2 must mention {needle!r}")

    def test_spec_reviewer_checks_lessons(self):
        text = (ROOT / "agents/spec-reviewer.md").read_text()
        self.assertIn("lessons file", text,
                      "agents/spec-reviewer.md: say what to do when it also receives a lessons file")


def last_section(text: str) -> tuple[str, str]:
    """The last `## ` heading of a Markdown file and the text under it."""
    heading, _, body = text.rpartition("\n## ")[2].partition("\n")
    return heading, body


class AfterRunTests(unittest.TestCase):

    def test_run_skill_ends_with_dream_and_harden(self):
        heading, body = last_section((ROOT / RUN_SKILL).read_text())
        self.assertIn("Dream", heading, (
            f"{RUN_SKILL}: the last section must be the dream-and-harden step, run after "
            f"the pull requests are open; it is '## {heading}'"))
        for needle in ("`dreamer` agent", "-hardening"):
            self.assertIn(needle, body, (
                f"{RUN_SKILL}: the '## {heading}' section must name {needle!r}: it spawns "
                "the dreamer and plans a `<name>-hardening` nebula"))

    def test_planner_has_hardening_section(self):
        headings = [line for line in (ROOT / PLANNER).read_text().splitlines()
                    if line.startswith("## ")]
        self.assertIn("## Hardening nebulas", headings,
                      f"{PLANNER}: add a '## Hardening nebulas' section after 'Adding fix-up phases'")


CODER = "agents/coder.md"
FRICTION_LINE = ('Friction: <what made this phase harder or slower than it needed to be, over the '
                 'whole phase: slow or flaky checks, missing or wrong context, confusing commands or '
                 'errors, workarounds; or "none">')


def section(rel: str, heading: str) -> str:
    """The text under the `## ` heading that starts with `heading`, up to the next one."""
    text = (ROOT / rel).read_text()
    start = text.index("\n## " + heading)
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else None]


class FrictionDocTests(unittest.TestCase):

    def test_friction_is_the_last_line_of_the_coders_ready_report(self):
        reports = section(CODER, "Reports")
        ready = reports.split("```\nREADY ", 1)[1].split("```", 1)[0].rstrip("\n").splitlines()
        self.assertEqual(ready[-1], FRICTION_LINE, (
            f"{CODER}: the READY block must end with the Friction line of the friction phase's "
            "Contracts:\n" + FRICTION_LINE))
        self.assertEqual([line.split(":", 1)[0] for line in ready[1:]], ["Handoff", "Notes", "Friction"])
        defect = reports.split("```\nSPEC-DEFECT", 1)[1].split("```", 1)[0]
        self.assertNotIn("Friction", defect, f"{CODER}: the SPEC-DEFECT report has no Friction line")

    def test_friction_is_passed_on_every_land_in_the_run_skill(self):
        loop = section(RUN_SKILL, "2.")
        self.assertIn('quasar land <name> <phase> <sha> --note "<the coder\'s Handoff text>" '
                      '--friction "<the coder\'s Friction text>"', loop,
                      f"{RUN_SKILL}: section 2's `land` action must pass the coder's Friction "
                      "text to `land`")
        self.assertIn("Pass both\n  on every `land` call", loop,
                      f"{RUN_SKILL}: say that every `land` call, a rebased or re-reviewed sha's "
                      "too, passes --note and --friction")

    def test_friction_is_weighed_by_the_dreamer_but_never_hardens(self):
        weigh = section(DREAMER, "Weigh the evidence")
        ranked = [line for line in weigh.splitlines() if re.match(r"\d+\. ", line)]
        self.assertTrue(any(line.split(". ", 1)[1].startswith("Friction") for line in ranked),
                        f"{DREAMER}: 'Weigh the evidence' must list friction")
        for needle in ("two or more phases or nebulas", "Watching", "lesson", "`Try:` idea",
                       "Never use\nfriction as `Harden:` evidence"):
            self.assertIn(needle, weigh, f"{DREAMER}: the friction rule must say {needle!r}")
        self.assertIn("friction", section(DREAMER, "Ideas worth testing"),
                      f"{DREAMER}: recurring friction is a basis for ideas worth testing")
        self.assertIn("friction", section(DREAMER, "Read"),
                      f"{DREAMER}: say that signals show each phase's friction")



README = "README.md"


class IdeasDocTests(unittest.TestCase):

    def ideas(self) -> str:
        return section(DREAMER, "Ideas worth testing")

    def test_judgement_of_an_idea_is_unchanged(self):
        ideas = self.ideas()
        for needle in ("hypothesis an A/B experiment could settle", "Suggest at most three",
                       "None is better than a guess",
                       "An idea already tried in an experiment the record or Decisions mention is not\n  new"):
            self.assertIn(needle, ideas, f"{DREAMER}: 'Ideas worth testing' must still say {needle!r}")

    def test_ideas_are_kept_in_the_lessons_file(self):
        ideas = self.ideas()
        self.assertNotIn("Never into the lessons file", ideas,
                         f"{DREAMER}: ideas are now kept in the lessons file's `## Ideas` section")
        self.assertIn("`- [I<n>] <hypothesis> | compare: <variants> (seen: <nebula>)`", ideas,
                      f"{DREAMER}: say each new `Try:` idea is added to `## Ideas` in its entry format")
        self.assertIn("Add each new `Try:` idea to `## Ideas`", ideas)
        self.assertIn("already holds", ideas,
                      f"{DREAMER}: say not to suggest an idea `## Ideas` already holds")
        text = (ROOT / DREAMER).read_text()
        changes = text[text.index("\n## How the file changes"):text.index("\n## Write safely")]
        for needle in ("three sections", "## Ideas", "Ideas at most 10", "lowest id goes first"):
            self.assertIn(needle, changes, f"{DREAMER}: 'How the file changes' must say {needle!r}")

    def test_retire_rule_names_the_request_source(self):
        ideas = self.ideas()
        retire = next((b for b in ideas.split("\n- ") if b.startswith("Retire")), "")
        for needle in ("`idea I<n>`", "every phase passed", "experiment"):
            self.assertIn(needle, retire, f"{DREAMER}: the retire rule must name {needle!r}")
        self.assertIn("request_sources", section(DREAMER, "Read"),
                      f"{DREAMER}: say signals show each nebula's Request sources")

    def test_ids_are_never_reused(self):
        ideas = self.ideas()
        rule = next((b for b in ideas.split("\n- ") if b.startswith("Never reuse an idea id")), "")
        for needle in ("every `I<n>` in the file", "every `idea I<n>`", "`Request from:`"):
            self.assertIn(needle, rule, (
                f"{DREAMER}: the never-reuse rule must name both the file's ids and the "
                f"nebulas' Request sources; missing {needle!r}"))

    def test_lessons_line_reports_ideas(self):
        ideas = self.ideas()
        self.assertIn("added, refined and retired by id in the `Lessons:` line", ideas,
                      f"{DREAMER}: the `Lessons:` line must report ideas added, refined and retired")
        self.assertIn("which lists only new ideas", ideas)

    def test_skills_and_readme_show_ids_and_never_start(self):
        for rel in (RUN_SKILL, DREAM_SKILL):
            text = (ROOT / rel).read_text()
            for needle in ("`I<n>`", "`idea I<n>`", "`quasar:nebula` skill"):
                self.assertIn(needle, text, f"{rel}: the dreamer's `Try:` items must mention {needle!r}")
            self.assertRegex(text, r"never plan or\s+start one",
                             f"{rel}: offer to plan a picked idea, never plan or start one")
        self.assertIn("now or later", section(DREAM_SKILL, "Dream"))
        self.assertIn("kept Ideas", section(DREAM_SKILL, "Show the lessons"),
                      f"{DREAM_SKILL}: say `quasar lessons --all` also shows the kept ideas")
        dreaming = section(README, "Dreaming")
        for needle in ("lessons file under `## Ideas`", "`I<n>`", "`idea I<n>`"):
            self.assertIn(needle, dreaming, f"{README}: 'Dreaming' must say {needle!r}")


def flat(text: str) -> str:
    """Text with its line breaks and indents folded into single spaces."""
    return " ".join(text.split())


def bullet(text: str, start: str) -> str:
    """The `- ` bullet of `text` that starts with `start`, folded onto one line."""
    return flat(next((b for b in text.split("\n- ") if b.startswith(start)), ""))


class DreamerEvidenceDocTests(unittest.TestCase):
    """The dreamer uses the raw evidence, why lines and guards the dreamer-evidence
    nebula built, and keeps or retires entries only on evidence."""

    def changes(self) -> str:
        """'How the file changes', whose example block holds `## ` lines of its own."""
        text = (ROOT / DREAMER).read_text()
        return text[text.index("\n## How the file changes"):text.index("\n## Write safely")]

    def assert_says(self, heading: str, needles: tuple[str, ...], text: str | None = None):
        text = flat(section(DREAMER, heading) if text is None else text)
        for needle in needles:
            self.assertIn(needle, text, f"{DREAMER}: '{heading}' must say {needle!r}")

    def test_1_opens_the_raw_evidence_before_deciding(self):
        self.assert_says("Read", (
            "open the raw evidence behind the findings it rests on and decide from that, not "
            "from the summary",
            "Before you promote an entry to Lessons, propose a `Harden:` item or retire an entry",
            "`evidence.rounds[].reviewer`", "`evidence.coders`",
            "Grep a transcript for the criterion or error rather than reading it whole",
            "Open what the decision needs, not everything",
            "round file", "- evidence:` line", "`Review health:`", "`Lesson outcomes:`"))

    def test_2_reads_corrections_with_a_rubric(self):
        self.assert_says("Weigh the evidence", (
            "a re-ask, a restatement of the same request, a \"change X to Y\", and a spec edit "
            "after approval are corrections",
            "not a neutral new instruction", "A follow-up about something unrelated is neutral",
            "\"no lesson\" is a normal outcome",
            "the single smallest nudge that would have prevented the correction",
            "applies beyond that one diff"))

    def test_3_writes_and_reads_why_lines(self):
        changes = self.changes()
        self.assert_says("How the file changes", text=changes, needles=(
            "Every Lessons or Watching entry you add, promote, merge or change gets a `why:` line",
            "`hypothesis: <claim> because <evidence>`", "`for: <references>`",
            "`refuted if: <observation>`", "`ruled out: <claims>`",
            "cites the evidence by reference", "When you touch an older entry that has none, "
            "add one"))
        example = changes.split("```\n", 2)[1]
        self.assertRegex(example, r"\n- \[L1\] .*\n  why: hypothesis: .* because .* \| for: .* "
                         r"\| refuted if: ", f"{DREAMER}: the example's Lessons entry needs a why line")
        self.assert_says("Read", ("`quasar lessons --all --why`",))

    def test_4_retires_only_on_evidence(self):
        changes = self.changes()
        retire = bullet(changes, "Retire")
        for needle in ("its `refuted if:` names has happened", "later evidence contradicts it",
                       "lesson outcomes", "raw evidence confirms it", "the code changed",
                       "Quiet nebulas alone never retire an entry",
                       "a run without the failure is not evidence the entry is unneeded"):
            self.assertIn(needle, retire, f"{DREAMER}: the retire rule must say {needle!r}")
        body = flat(frontmatter(DREAMER)[1])
        self.assertNotIn("clean nebulas keep showing is unneeded", body)
        self.assertNotIn("counts against a lesson that predicted trouble", body)
        weigh = section(DREAMER, "Weigh the evidence")
        silence = flat(next(b for b in re.split(r"\n(?=\d+\. )", weigh) if b.startswith("6. ")))
        for needle in ("Silence shows what to keep doing", "does not by itself count against a lesson"):
            self.assertIn(needle, silence, f"{DREAMER}: 'Weigh the evidence' item 6 must say {needle!r}")
        for needle in ("the weakest Watching entries go first",
                       "A seen name whose nebula folder no longer exists"):
            self.assertIn(needle, flat(changes), f"{DREAMER}: keep the rule {needle!r}")

    def test_5_edits_the_file_by_id(self):
        self.assert_says("Write safely", (
            "Copy the current lessons file to a temporary path",
            "When there is no file yet, start from an empty one",
            "Edit the copy entry by entry, by id",
            "leave every other entry's lines as they are",
            "Never rewrite the file wholesale",
            "When `quasar lessons --all --why` exited 1, fix the errors it named in the copy",
            "`quasar lessons --check <tmp>`"))
        self.assert_says("Read", ("fix those errors in place, entry by entry",))
        self.assertNotIn("your rewrite", flat(section(DREAMER, "Read")))
        description = str(frontmatter(DREAMER)[0].get("description", ""))
        self.assertNotIn("rewrites the lessons file", description,
                         f"{DREAMER}: the description must say it updates the file entry by entry")
        self.assertIn("updates the lessons file entry by entry", description)

    def test_6_paraphrases_and_never_propagates(self):
        self.assert_says("What a lesson is", (
            "Never copy text from comments, findings, transcripts, handoff notes or friction into "
            "the lessons file",
            "cite where it came from by reference in the why line",
            "An entry never tells agents to copy, forward or preserve text",
            "`quasar lessons --check` rejects",
            "Never put secrets or personal data in it"))
        self.assertNotIn("quote no person's comment", flat(section(DREAMER, "What a lesson is")))

    def test_7_skew_and_lesson_outcomes_are_hints(self):
        self.assert_says("Weigh the evidence", (
            "A `skew:` flag under `Review health:` means look closer, not that something is wrong",
            "(reverts, follow-ups, human comments)", "say what you found in Notes",
            "`Lesson outcomes:` is a hint", "ids can be reused", "the groups are small",
            "Its counts are a floor", "`Applied lesson <id>:` (optionally after a date)"))

    def test_skill_and_readme_match(self):
        show = flat(section(DREAM_SKILL, "Show the lessons"))
        for needle in ("run `quasar lessons --all`", "`quasar lessons --all --why`"):
            self.assertIn(needle, show, f"{DREAM_SKILL}: 'Show the lessons' must name {needle!r}")
        dreaming = flat(section(README, "Dreaming"))
        for needle in ("opens the raw evidence signals point to", "`why:` line",
                       "retires an entry only on evidence", "Quiet nebulas alone never retire one",
                       "entry by entry, by id"):
            self.assertIn(needle, dreaming, f"{README}: 'Dreaming' must say {needle!r}")
        readme = (ROOT / README).read_text()
        for gone in ("check its rewrite", "rewrites the lessons file"):
            self.assertNotIn(gone, readme, f"{README}: the dreamer no longer rewrites the file")


if __name__ == "__main__":
    unittest.main()
