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

import quasar  # noqa: E402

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
- <the hypothesis, one sentence> | compare: <the variants an experiment would run> | evidence: <what in the record suggests it>
Notes: <one line, or "none">
"""


def frontmatter(rel: str) -> tuple[dict, str]:
    return quasar.parse_frontmatter((ROOT / rel).read_text())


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


if __name__ == "__main__":
    unittest.main()
