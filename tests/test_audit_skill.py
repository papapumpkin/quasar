"""The audit skill: skills/audit/SKILL.md must name the commands, lenses and agents it
relies on, so renaming any of them breaks this test instead of the skill.

Run: python3 -m unittest -v tests/test_audit_skill.py (also picked up by discovery).
"""

import argparse
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from quasar_core import audit  # noqa: E402
from quasar_core import cli  # noqa: E402
from quasar_core import spectext  # noqa: E402

SKILL = "skills/audit/SKILL.md"
LENSES = ("general", "edge-cases", "safety")
AGENTS = ("auditor", "verifier")


def subparsers(parser: argparse.ArgumentParser) -> dict:
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return action.choices


class AuditSkillTests(unittest.TestCase):

    meta, body = spectext.parse_frontmatter((ROOT / SKILL).read_text())

    def test_audit_skill_frontmatter(self):
        self.assertEqual(self.meta.get("name"), "audit", f"{SKILL}: set 'name: audit'")
        self.assertIn("Use when", str(self.meta.get("description", "")),
                      f"{SKILL}: the description must say when to use the skill")
        self.assertTrue(self.meta.get("argument-hint"), f"{SKILL}: set an argument-hint")

    def test_audit_skill_names_every_audit_subcommand(self):
        actions = subparsers(subparsers(cli.build_parser())["audit"])
        self.assertEqual(set(actions), {"start", "checkout", "record", "report", "clean"},
                         "quasar audit's subcommands changed; update the skill and this test")
        for action in actions:
            with self.subTest(action=action):
                self.assertRegex(self.body, rf"`quasar audit {action}\b", (
                    f"{SKILL}: the skill must run `quasar audit {action}`"))
        for kind in audit.SHAPES:
            with self.subTest(kind=kind):
                self.assertIn(f"`quasar audit record <id> {kind} <file>`", self.body, (
                    f"{SKILL}: the skill must record {kind} with `quasar audit record`"))
        self.assertIn("`quasar audit start --range A..B`", self.body)
        self.assertIn("`quasar list`", self.body)
        self.assertIn("`quasar dir ", self.body)

    def test_audit_skill_names_the_lenses(self):
        auditor = (ROOT / "agents/auditor.md").read_text()
        for lens in LENSES:
            with self.subTest(lens=lens):
                self.assertIn(f"`{lens}`", self.body, f"{SKILL}: spawn an auditor with lens {lens}")
                self.assertIn(f"- `{lens}`:", auditor,
                              f"agents/auditor.md no longer defines the {lens} lens the skill uses")

    def test_audit_skill_names_both_agents(self):
        for name in AGENTS:
            with self.subTest(agent=name):
                meta, _ = spectext.parse_frontmatter((ROOT / f"agents/{name}.md").read_text())
                self.assertEqual(meta.get("name"), name, f"agents/{name}.md: name changed")
                self.assertIn(f"`{name}` agent", self.body, f"{SKILL}: spawn the `{name}` role")

    def test_audit_skill_states_its_rules(self):
        flat = re.sub(r"\s+", " ", self.body)
        for text in ("Never commit, push or open anything", "Never edit records by hand",
                     "resume that agent once", "carry on without it", "`rm -f`",
                     "`mktemp`", "verify-1", "Only `bug` and `risk` issues are verified",
                     "only the committed code", "the `quasar:nebula` skill",
                     "<plugin-root>/skills/nebula/COMMANDS.md", "<plugin-root>/hosts/",
                     "with fresh context", "is not more likely to be real",
                     "confirmation only from verification", "by how many lenses found it",
                     "never how many lenses found it"):
            with self.subTest(text=text):
                self.assertIn(text, flat, f"{SKILL}: must say {text!r}")


if __name__ == "__main__":
    unittest.main()
