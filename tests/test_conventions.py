"""Quasar's own conventions, checked as tests.

A convention that lives only in prose is forgotten; one that lives here fails the
moment it is broken, with a message that says how to fix it. When you add a
convention to this repository, add its test here.

Run: python3 -m unittest tests/test_conventions.py (also picked up by discovery).
"""

import argparse
import ast
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import quasar  # noqa: E402

PARAGRAPH_START = "- **Never run a command that can wait forever.**"
PARAGRAPH_END = "variable or give a shell function a short name like `g`."
PARAGRAPH_REFERENCE = "agents/coder.md"
PARAGRAPH_FILES = [
    "agents/coder.md",
    "agents/reviewer.md",
    "agents/spec-reviewer.md",
    "agents/dreamer.md",
    "agents/auditor.md",
    "agents/verifier.md",
    "skills/nebula/COMMANDS.md",
]


def wait_forever_paragraph(rel: str) -> list[str] | None:
    """The lines from the paragraph's start to its end in ROOT/rel, or None if either is missing."""
    lines = (ROOT / rel).read_text().splitlines()
    for i, line in enumerate(lines):
        if line.startswith(PARAGRAPH_START):
            for j in range(i, len(lines)):
                if lines[j].rstrip().endswith(PARAGRAPH_END):
                    return lines[i:j + 1]
            return None
    return None


def doc_files() -> list[Path]:
    """Where a person or agent would look for how to use a subcommand."""
    files = [ROOT / "README.md"]
    files += sorted((ROOT / "skills").glob("*/SKILL.md"))
    files += sorted((ROOT / "skills" / "nebula").glob("*.md"))
    files += sorted((ROOT / "agents").glob("*.md"))
    return list(dict.fromkeys(files))


class ConventionTests(unittest.TestCase):

    def test_scripts_import_only_standard_library(self):
        siblings = {p.stem for p in SCRIPTS.glob("*.py")}
        allowed = set(sys.stdlib_module_names) | siblings
        problems = []
        for path in sorted(SCRIPTS.glob("*.py")):
            rel = path.relative_to(ROOT)
            tree = ast.parse(path.read_text(), filename=str(rel))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        problems.append(f"{rel}:{node.lineno}: relative import "
                                        f"'from {'.' * node.level}{node.module or ''} import ...'")
                        continue
                    names = [node.module]
                else:
                    continue
                for name in names:
                    if name.split(".")[0] not in allowed:
                        problems.append(f"{rel}:{node.lineno}: imports '{name}'")
        self.assertFalse(problems, (
            "Scripts under scripts/ must use the Python standard library only (README.md: "
            "'python3 (standard library only)'), and may import each other by plain module "
            "name. Not allowed:\n  " + "\n  ".join(problems) + "\n"
            "Fix: remove the import and do the same with the standard library, or copy the "
            "small piece you need into the script. Don't add a dependency."))

    def test_wait_forever_paragraph_is_identical(self):
        reference = wait_forever_paragraph(PARAGRAPH_REFERENCE)
        self.assertIsNotNone(reference, (
            f"{PARAGRAPH_REFERENCE}: can't find the paragraph that starts "
            f"'{PARAGRAPH_START}' and ends '{PARAGRAPH_END}'. Restore it from one of "
            f"{', '.join(f for f in PARAGRAPH_FILES if f != PARAGRAPH_REFERENCE)}, "
            "where it is the same text."))
        for rel in PARAGRAPH_FILES[1:]:
            with self.subTest(file=rel):
                others = ", ".join(f for f in PARAGRAPH_FILES if f != rel)
                para = wait_forever_paragraph(rel)
                self.assertIsNotNone(para, (
                    f"{rel}: can't find the paragraph that starts '{PARAGRAPH_START}' and "
                    f"ends '{PARAGRAPH_END}'. Restore it from one of {others}, where it is "
                    "the same text."))
                if para == reference:
                    continue
                n = next((i for i, (a, b) in enumerate(zip(para, reference)) if a != b),
                         min(len(para), len(reference)))
                mine = para[n] if n < len(para) else "(paragraph ends here)"
                ref = reference[n] if n < len(reference) else "(paragraph ends here)"
                self.fail(
                    f"{rel}: the 'Never run a command that can wait forever' paragraph differs "
                    f"from {PARAGRAPH_REFERENCE}, the reference, at its line {n + 1}:\n"
                    f"  {rel}: {mine.strip()}\n"
                    f"  {PARAGRAPH_REFERENCE}: {ref.strip()}\n"
                    f"Fix: the paragraph must be identical in all {len(PARAGRAPH_FILES)} files "
                    f"({', '.join(PARAGRAPH_FILES)}). Whichever one moved, make the same "
                    "change in all of them together, or undo it.")

    def test_every_subcommand_is_documented(self):
        parser = quasar.build_parser()
        subparsers = next(a for a in parser._actions
                          if isinstance(a, argparse._SubParsersAction))
        commands = sorted(subparsers.choices)
        self.assertTrue(commands, "build_parser() registers no subcommands")
        files = doc_files()
        text = "\n".join(p.read_text() for p in files)
        missing = [c for c in commands
                   if not re.search(rf"\bquasar(?:\.py)? {re.escape(c)}(?![\w-])", text)]
        where = ", ".join(str(p.relative_to(ROOT)) for p in files)
        self.assertFalse(missing, (
            f"scripts/quasar.py: build_parser() registers subcommands that no doc mentions as "
            f"'quasar <cmd>' or 'quasar.py <cmd>': {', '.join(missing)}.\n"
            f"Fix: document each in README.md (and in the skill or agent prompt that runs it), "
            f"showing it as 'quasar.py {missing[0] if missing else '<cmd>'} ...'. "
            f"Searched: {where}."))

    def test_plugin_version_is_semver(self):
        rel = ".claude-plugin/plugin.json"
        version = json.loads((ROOT / rel).read_text()).get("version")
        self.assertRegex(str(version), r"^\d+\.\d+\.\d+$", (
            f"{rel}: 'version' is {version!r}, but it must be MAJOR.MINOR.PATCH, three "
            "numbers such as 2.2.0. Fix: set it to that form; a user-visible change bumps "
            "MINOR and resets PATCH to 0."))


def section(text: str, heading: str) -> str:
    """The body of the markdown section that starts with heading, up to the next heading of its level."""
    level = heading.split(" ")[0]
    start = text.index(heading + "\n") + len(heading) + 1
    rest = re.search(rf"^{re.escape(level)} ", text[start:], re.M)
    return text[start:start + rest.start()] if rest else text[start:]


class RunPromptTests(unittest.TestCase):
    """The run skill, the reviewer and FORMAT.md say what actually works."""

    run_skill = (ROOT / "skills/run/SKILL.md").read_text()
    reviewer = (ROOT / "agents/reviewer.md").read_text()
    format_ = (ROOT / "skills/nebula/FORMAT.md").read_text()

    def test_audit_run_prompts_no_fixed_tmp_paths(self):
        fixed = sorted(set(re.findall(r"/tmp/quasar-[^\s`]*", self.run_skill)))
        self.assertEqual(fixed, ["/tmp/quasar-judge-setup.log"], (
            "the run skill writes notes, reviews, defect reports and PR bodies under "
            "the nebula's <scratch> directory; only the judge-setup log stays in /tmp"))

    def test_audit_run_prompts_scratch_files_are_deleted(self):
        for name in ("<phase>-notes.md", "<phase>-review.md", "<phase>-defect.md",
                     "<phase>-pr.md", "pr.md"):
            self.assertIn(f"<scratch>/{name}", self.run_skill, name)
        self.assertIn("rm -f <scratch>/<phase>-review.md <scratch>/<phase>-notes.md", self.run_skill)
        self.assertIn("rm -f <scratch>/<phase>-defect.md", self.run_skill)
        self.assertIn("once its `gh pr create` succeeds", self.run_skill)
        self.assertIn("mkdir -m 700 -p", self.run_skill)
        record = self.run_skill.index("quasar review <name> <phase> <sha> pass --report")
        self.assertLess(record, self.run_skill.index("rm -f <scratch>/<phase>-review.md"),
                        "the notes and review files are deleted only after the review is recorded")

    def test_audit_run_prompts_reviewer_gets_notes_path_not_text(self):
        ready = section(self.run_skill, "## 3. The quasar loop: handle each coder report")
        write = ready.index("to `<scratch>/<phase>-notes.md`")
        spawn = ready.index("Spawn a **new** `quasar:reviewer`")
        self.assertLess(write, spawn, "the notes file is written before the reviewer is spawned")
        spawn_text = ready[spawn:ready.index("quasar agent <name> <phase> reviewer")]
        self.assertIn("the notes file's path", spawn_text)
        self.assertNotIn("the coder's `Notes` section labelled", spawn_text)
        step5 = re.search(r"^5\. (.*?)^6\. ", self.reviewer, re.M | re.S).group(1)
        self.assertIn("`Notes` section", step5)
        self.assertIn("at the path you\n   were given", step5)

    def test_audit_run_prompts_review_cap_resumes_same_coder(self):
        cap = re.search(r"`fail`, exit 5:(.*?)If the\s+spec is right", self.run_skill, re.S)
        self.assertIsNotNone(cap)
        self.assertIn("quasar start <name> <phase>", cap.group(1))
        self.assertIn("resume the same\n     coder", cap.group(1))

    def test_audit_run_prompts_reviewer_none_has_no_catch(self):
        template = re.search(r"^```\nVERDICT:.*?^```", self.reviewer, re.M | re.S).group(0)
        for line in template.splitlines():
            if "none" in line.lower():
                self.assertNotIn("Catch:", line, line)

    def test_audit_run_prompts_format_warns_about_pipefail(self):
        how = section(self.format_, "## How commands run")
        self.assertIn("set -o pipefail;", how)
        self.assertIn("last command's", how)

    def test_audit_run_prompts_section7_does_not_claim_prs_open(self):
        dream = section(self.run_skill, "## 7. Dream and harden")
        self.assertNotIn("already open", dream)


if __name__ == "__main__":
    unittest.main()
