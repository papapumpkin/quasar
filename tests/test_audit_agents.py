"""The audit's agent prompts: what agents/auditor.md and agents/verifier.md must say
for the audit skill to spawn them and read their replies.

Run: python3 -m unittest -v tests/test_audit_agents.py (also picked up by discovery).
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from quasar_core import spectext  # noqa: E402

AUDITOR = "agents/auditor.md"
VERIFIER = "agents/verifier.md"

# Each prompt's reply format: every key and every allowed value the audit records check.
REPLY = {
    AUDITOR: {
        "keys": ["reviewer", "lens", "findings", "title", "location", "severity", "what",
                 "reproduce"],
        "values": ["bug", "risk", "nit"],
    },
    VERIFIER: {
        "keys": ["results", "issue", "kind", "outcome", "files", "path", "content", "command",
                 "output", "explanation"],
        "values": ["behaviour", "safety", "docs", "dead-code", "confirmed", "refuted",
                   "unconfirmed"],
    },
}

TOOLS = {
    AUDITOR: "Read, Grep, Glob, Bash",
    VERIFIER: "Read, Write, Edit, Grep, Glob, Bash",
}

# The audit reviews any repository, so the prompts must not point at quasar's own files.
QUASAR_FILES = ["scripts/", "skills/", "agents/", "quasar.py", "SKILL.md", "guard.py",
                "${CLAUDE_PLUGIN_ROOT}", "<plugin-root>"]


def frontmatter(rel: str) -> tuple[dict, str]:
    return spectext.parse_frontmatter((ROOT / rel).read_text())


def json_block(body: str) -> str:
    """The last fenced json block in body."""
    start = body.rindex("```json\n") + len("```json\n")
    return body[start:body.index("```", start)]


class AuditAgentsTests(unittest.TestCase):

    def test_audit_agents_frontmatter(self):
        for rel in (AUDITOR, VERIFIER):
            with self.subTest(file=rel):
                meta, _ = frontmatter(rel)
                name = Path(rel).stem
                self.assertEqual(meta.get("name"), name, f"{rel}: set 'name: {name}'")
                self.assertEqual(meta.get("tools"), TOOLS[rel], f"{rel}: set 'tools: {TOOLS[rel]}'")
                self.assertEqual(meta.get("model"), "inherit", f"{rel}: set 'model: inherit'")
                description = str(meta.get("description", ""))
                for text in ("audit skill", "not for general use"):
                    self.assertIn(text, description, (
                        f"{rel}: the description must say the audit skill spawns it and it is "
                        f"not for general use (missing {text!r})"))

    def test_audit_agents_auditor_cannot_write(self):
        meta, _ = frontmatter(AUDITOR)
        tools = {t.strip() for t in str(meta.get("tools", "")).split(",")}
        self.assertFalse(tools & {"Write", "Edit", "NotebookEdit"},
                         f"{AUDITOR}: the auditor only reads; drop Write, Edit and NotebookEdit")

    def test_audit_agents_reply_names_every_field(self):
        for rel, reply in REPLY.items():
            with self.subTest(file=rel):
                _, body = frontmatter(rel)
                example = json_block(body)
                missing = [k for k in reply["keys"] if f'"{k}"' not in example]
                self.assertFalse(missing, (
                    f"{rel}: the reply's json example lacks the keys {', '.join(missing)}; "
                    "the audit records read every one of them"))
                missing = [v for v in reply["values"] if f"`{v}`" not in body]
                self.assertFalse(missing, (
                    f"{rel}: the prompt never names the allowed values {', '.join(missing)}"))

    def test_audit_agents_do_not_review_quasar_itself(self):
        for rel in (AUDITOR, VERIFIER):
            with self.subTest(file=rel):
                _, body = frontmatter(rel)
                found = [f for f in QUASAR_FILES if f in body]
                self.assertFalse(found, (
                    f"{rel}: names quasar's own files ({', '.join(found)}); the audit reviews "
                    "any repository, so describe what to read in general terms"))

    def test_audit_agents_auditor_answers_questions_from_the_code(self):
        _, body = frontmatter(AUDITOR)
        flat = " ".join(body.split())
        for text in ("Turn each suspected problem into an explicit question about the code",
                     "A question you cannot answer from the code", "is not a finding",
                     "`what`: the question you asked, its answer with the `file:line`",
                     "A claim that something is a defect is not evidence that it is",
                     "another reviewer's finding", "## Where intent comes from"):
            with self.subTest(text=text):
                self.assertIn(text, flat, (
                    f"{AUDITOR}: must say {text!r}; the auditor answers each suspected problem "
                    "from the code path, and claims of a defect are not evidence of one"))


if __name__ == "__main__":
    unittest.main()
