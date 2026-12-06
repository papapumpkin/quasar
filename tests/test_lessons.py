"""Tests for the lessons file: scripts/lessons.py and `quasar.py lessons`.

Run: python3 -m unittest -v tests/test_lessons.py
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_quasar import Fixture  # noqa: E402

import lessons  # noqa: E402  (test_quasar puts scripts/ on sys.path)
import quasar  # noqa: E402

VALID = """\
# Lessons

Short paragraph before the sections.

## Lessons
- [L1] Split a phase that touches the parser and the page. (seen: alpha, beta)
- [L3] A longer entry may wrap onto continuation lines
  indented by two spaces. (seen: alpha, gamma,
  beta)

## Watching
- [W1] Seen once so far. (seen: beta, beta)
"""


VALID_IDEAS = """\
# Lessons

## Lessons
- [L1] Twice. (seen: alpha, beta)

## Watching
- [W1] Once. (seen: beta)

## Ideas
- [I1] Naming the test command in Context saves a check run | compare: with vs without
  the command (seen: gamma)
- [I4] Smaller phases get fewer review rounds | compare: one phase per file vs one
  phase per feature (seen: alpha)
"""


def words(n: int) -> str:
    return " ".join(f"w{i}" for i in range(n))


class LessonsTests(Fixture):
    def setUp(self):
        super().setUp()
        self.root = quasar.quasar_home() / quasar.repo_key(quasar.repo_root("."))
        for name in ("alpha", "beta", "gamma"):
            (self.root / name).mkdir(parents=True)
            (self.root / name / "nebula.md").write_text("---\ntitle: x\n---\n")
        (self.root / "notes").mkdir()      # a folder without nebula.md is not a nebula
        self.path = self.root / "lessons.md"

    def write(self, text: str) -> None:
        self.path.write_text(text)

    def errors(self, text: str) -> list[str]:
        self.write(text)
        return lessons.check(self.path, lessons.nebula_names(self.repo))

    def assert_one_error(self, text: str, line: int, eid: str, fragment: str) -> None:
        errs = self.errors(text)
        self.assertEqual(len(errs), 1, errs)
        self.assertTrue(errs[0].startswith(f"{self.path}:{line}: {eid}: "), errs[0])
        self.assertIn(fragment, errs[0])
        code, out = self.run_cli("lessons", "--check")
        self.assertEqual((code, out), (1, errs[0] + "\n"))

    # -- module API ------------------------------------------------------

    def test_path_and_constants(self):
        self.assertEqual(lessons.lessons_path(self.repo), self.path)
        self.assertEqual((lessons.MAX_ENTRIES, lessons.MAX_WORDS), (15, 60))
        self.assertEqual(lessons.MAX_IDEAS, 10)
        self.assertEqual(lessons.nebula_names(self.repo), {"alpha", "beta", "gamma"})

    def test_parse_valid_file_with_wrapped_entries(self):
        entries, errs = lessons.parse(VALID)
        self.assertEqual(errs, [])
        self.assertEqual(entries, [
            {"id": "L1", "section": "lessons", "text": "Split a phase that touches the parser and the page.",
             "seen": ["alpha", "beta"], "line": 6},
            {"id": "L3", "section": "lessons",
             "text": "A longer entry may wrap onto continuation lines indented by two spaces.",
             "seen": ["alpha", "gamma", "beta"], "line": 7},
            {"id": "W1", "section": "watching", "text": "Seen once so far.", "seen": ["beta"], "line": 12},
        ])
        self.write(VALID)
        self.assertEqual(lessons.check(self.path, {"alpha", "beta", "gamma"}), [])

    def test_empty_and_missing_sections(self):
        for text in ("", "# Lessons\n", "# Lessons\n\n## Lessons\n\n## Watching\n",
                     "## Watching\n- [W2] Once. (seen: alpha)\n",
                     "## Lessons\n- [L1] Twice. (seen: alpha, beta)\n"):
            with self.subTest(text=text):
                self.assertEqual(self.errors(text), [])

    # -- each rule alone -------------------------------------------------

    def test_unknown_heading(self):
        self.assert_one_error("## Lessons\n- [L1] A. (seen: alpha, beta)\n\n## Other\n- anything\n",
                              4, "-", "unknown heading '## Other'")
        errs = self.errors("## Other\n")
        self.assertIn("only '## Lessons', '## Watching' and '## Ideas' are allowed", errs[0])

    def test_heading_twice(self):
        self.assert_one_error("## Watching\n- [W1] A. (seen: alpha)\n## Watching\n- [W2] B. (seen: beta)\n",
                              3, "-", "'## Watching' appears twice")

    def test_malformed_entry(self):
        self.assert_one_error("## Lessons\n- L1 no brackets. (seen: alpha, beta)\n", 2, "-", "malformed entry")

    def test_line_outside_an_entry(self):
        self.assert_one_error("## Lessons\n- [L1] A. (seen: alpha, beta)\n\n  stray continuation\n",
                              4, "-", "not part of an entry")
        self.assert_one_error("## Lessons\nplain text\n", 2, "-", "not part of an entry")

    def test_wrong_id_prefix(self):
        self.assert_one_error("## Lessons\n- [W1] A. (seen: alpha, beta)\n", 2, "W1", "use L<number> here")
        self.assert_one_error("## Watching\n- [L1] A. (seen: alpha)\n", 2, "L1", "use W<number> here")
        self.assert_one_error("## Watching\n- [X1] A. (seen: alpha)\n", 2, "X1", "use W<number> here")

    def test_duplicate_id(self):
        self.assert_one_error("## Lessons\n- [L1] A. (seen: alpha, beta)\n- [L1] B. (seen: alpha, beta)\n",
                              3, "L1", "duplicate id 'L1' (first on line 2)")

    def test_missing_seen_list(self):
        self.assert_one_error("## Watching\n- [W1] No evidence.\n", 2, "W1", "no seen list")

    def test_empty_lesson_and_watching_text(self):
        empty = ("## Lessons\n"
                 "- [L1] (seen: alpha, beta)\n"
                 "## Watching\n"
                 "- [W1]   (seen: beta)\n")
        self.write(empty)
        expected = ("lessons.md:2: L1: add text before the evidence list\n"
                    "lessons.md:4: W1: add text before the evidence list\n")
        for flags in ((), ("--check",)):
            with self.subTest(flags=flags):
                code, out = self.run_cli("lessons", *flags)
                self.assertEqual((code, out.replace(str(self.path), "lessons.md")), (1, expected))
        print(expected, end="")

        filled = ("## Lessons\n"
                  "- [L1] Record the test command\n"
                  "  alongside each fixture. (seen: alpha, beta)\n"
                  "## Watching\n"
                  "- [W1] Keep fixtures small. (seen: beta)\n")
        self.write(filled)
        self.assertEqual(self.run_cli("lessons"), (0, filled.split("## Watching")[0]))
        code, out = self.run_cli("lessons", "--check")
        self.assertEqual((code, out), (0, "ok: 1 lessons, 1 watching, 0 ideas\n"))
        print(out, end="")

    def test_unknown_nebula(self):
        self.assert_one_error("## Watching\n- [W1] A. (seen: notes)\n", 2, "W1",
                              "'notes' in the seen list is not a nebula")

    def test_lesson_needs_two_nebulas(self):
        self.assert_one_error("## Lessons\n- [L1] A. (seen: alpha, alpha)\n", 2, "L1",
                              "needs evidence from 2 different nebulas")

    def test_watching_needs_one_nebula(self):
        self.assert_one_error("## Watching\n- [W1] A. (seen: )\n", 2, "W1", "the seen list is empty")

    def test_entry_cap(self):
        ok = "## Watching\n" + "".join(f"- [W{i}] A. (seen: alpha)\n" for i in range(1, 16))
        self.assertEqual(self.errors(ok), [])
        self.assert_one_error(ok + "- [W16] A. (seen: alpha)\n- [W17] A. (seen: alpha)\n",
                              17, "W16", "more than 15 entries under '## Watching'")

    def test_word_limit(self):
        self.assertEqual(self.errors(f"## Watching\n- [W1] {words(60)} (seen: alpha)\n"), [])
        self.assert_one_error(f"## Watching\n- [W1] {words(30)}\n  {words(31)}\n  (seen: alpha)\n",
                              2, "W1", "61 words, over the 60-word limit")

    # -- ideas -----------------------------------------------------------

    def test_valid_ideas_section(self):
        entries, errs = lessons.parse(VALID_IDEAS)
        self.assertEqual(errs, [])
        self.assertEqual([(e["id"], e["section"], e["seen"]) for e in entries], [
            ("L1", "lessons", ["alpha", "beta"]), ("W1", "watching", ["beta"]),
            ("I1", "ideas", ["gamma"]), ("I4", "ideas", ["alpha"])])
        self.assertEqual(entries[3]["text"], "Smaller phases get fewer review rounds | compare: "
                                             "one phase per file vs one phase per feature")
        self.assertEqual(self.errors(VALID_IDEAS), [])
        self.assertEqual(self.errors("## Ideas\n- [I1] A | compare: b vs c (seen: alpha)\n"), [])

    def test_idea_id_prefix_across_sections(self):
        self.assert_one_error("## Watching\n- [I1] A | compare: b (seen: alpha)\n", 2, "I1",
                              "id 'I1' is under '## Watching': use W<number> here, or move the entry "
                              "to '## Ideas'")
        self.assert_one_error("## Ideas\n- [W1] A | compare: b (seen: alpha)\n", 2, "W1",
                              "id 'W1' is under '## Ideas': use I<number> here, or move the entry "
                              "to '## Watching'")
        self.assert_one_error("## Ideas\n- [L1] A | compare: b (seen: alpha)\n", 2, "L1",
                              "use I<number> here, or move the entry to '## Lessons'")
        errs = self.errors("## Ideas\n- [X1] A | compare: b (seen: alpha)\n")
        self.assertEqual([e.split(": ", 2)[2] for e in errs], ["id 'X1' is under '## Ideas': use I<number> here"])
        self.assert_one_error("## Ideas\n- I1 no brackets | compare: b (seen: alpha)\n", 2, "-",
                              "start it with '- [I<number>] '")
        self.assert_one_error("## Ideas\n- [I1] A | compare: b (seen: alpha)\n- [I1] B | compare: c "
                              "(seen: beta)\n", 3, "I1", "duplicate id 'I1' (first on line 2)")

    def test_idea_needs_a_seen_list_naming_a_nebula(self):
        self.assert_one_error("## Ideas\n- [I1] A | compare: b\n", 2, "I1", "no seen list")
        self.assert_one_error("## Ideas\n- [I1] A | compare: b (seen: )\n", 2, "I1", "the seen list is empty")
        self.assert_one_error("## Ideas\n- [I1] A | compare: b (seen: zeta)\n", 2, "I1",
                              "'zeta' in the seen list is not a nebula")

    def test_idea_cap_is_ten(self):
        ok = "## Ideas\n" + "".join(f"- [I{i}] A | compare: b (seen: alpha)\n" for i in range(1, 11))
        self.assertEqual(self.errors(ok), [])
        self.assert_one_error(ok + "- [I11] A | compare: b (seen: alpha)\n", 12, "I11",
                              "more than 10 entries under '## Ideas': remove or merge entries until "
                              "at most 10 remain")

    def test_idea_word_limit(self):
        self.assertEqual(self.errors(f"## Ideas\n- [I1] {words(56)} | compare: a b (seen: alpha)\n"), [])
        self.assert_one_error(f"## Ideas\n- [I1] {words(30)}\n  {words(27)} | compare: a b\n  (seen: alpha)\n",
                              2, "I1", "61 words, over the 60-word limit")

    def test_idea_without_compare(self):
        self.assert_one_error("## Ideas\n- [I1] Smaller phases pass faster. (seen: alpha)\n", 2, "I1",
                              "an idea has the shape '<hypothesis> | compare: <variants>': add "
                              "'| compare: ' after the hypothesis, followed by what an experiment "
                              "would compare")
        self.assertEqual(self.errors("## Watching\n- [W1] No compare needed here. (seen: alpha)\n"), [])

    def test_ideas_shown_by_all_and_counted_in_summary(self):
        self.write(VALID_IDEAS)
        self.assertEqual(self.run_cli("lessons", "--check"), (0, "ok: 1 lessons, 1 watching, 2 ideas\n"))
        self.assertEqual(lessons.summary(self.path), "ok: 1 lessons, 1 watching, 2 ideas")
        code, out = self.run_cli("lessons")
        self.assertEqual((code, out), (0, "## Lessons\n- [L1] Twice. (seen: alpha, beta)\n"))
        code, out = self.run_cli("lessons", "--all")
        self.assertEqual(code, 0)
        self.assertEqual(out, VALID_IDEAS.split("\n", 2)[2])
        print(out, end="")

    # -- all together ----------------------------------------------------

    def test_every_error_reported_together(self):
        text = ("## Lessons\n"
                "- [L1] One nebula only. (seen: alpha)\n"          # 2: evidence
                "- [W1] Wrong prefix. (seen: alpha, beta)\n"       # 3: prefix
                "- [L1] Duplicate. (seen: alpha, beta)\n"          # 4: duplicate
                "- bad entry\n"                                     # 5: malformed
                "stray\n"                                           # 6: outside
                f"- [L2] {words(61)} (seen: alpha, beta)\n"         # 7: words
                "- [L4] No seen list.\n"                            # 8: seen
                "- [L5] Unknown. (seen: alpha, zeta)\n"             # 9: nebula
                "## Other\n"                                        # 10: heading
                "## Watching\n"
                + "".join(f"- [W{i}] A. (seen: beta)\n" for i in range(2, 18)))   # 27: cap
        errs = self.errors(text)
        self.assertEqual([e.split(": ")[0].rsplit(":", 1)[1] for e in errs],
                         ["2", "3", "4", "5", "6", "7", "8", "9", "10", "27"], errs)
        code, out = self.run_cli("lessons", "--check", str(self.path))
        self.assertEqual((code, out), (1, "".join(e + "\n" for e in errs)))
        code, out = self.run_cli("lessons")
        self.assertEqual((code, out), (1, "".join(e + "\n" for e in errs)))

    # -- commands --------------------------------------------------------

    def test_lessons_prints_entries_with_ids(self):
        self.write(VALID)
        code, out = self.run_cli("lessons", "--check")
        self.assertEqual((code, out), (0, "ok: 2 lessons, 1 watching, 0 ideas\n"))
        lessons_part = ("## Lessons\n"
                        "- [L1] Split a phase that touches the parser and the page. (seen: alpha, beta)\n"
                        "- [L3] A longer entry may wrap onto continuation lines\n"
                        "  indented by two spaces. (seen: alpha, gamma,\n"
                        "  beta)\n")
        self.assertEqual(self.run_cli("lessons"), (0, lessons_part))
        self.assertEqual(self.run_cli("lessons", "--all"),
                         (0, lessons_part + "\n## Watching\n- [W1] Seen once so far. (seen: beta, beta)\n"
                                              "\n## Ideas\n(none)\n"))

    def test_lessons_with_empty_sections(self):
        self.write("# Lessons\n")
        self.assertEqual(self.run_cli("lessons"), (0, "## Lessons\n(none)\n"))
        self.assertEqual(self.run_cli("lessons", "--all"), (0, "## Lessons\n(none)\n\n## Watching\n(none)\n\n## Ideas\n(none)\n"))
        self.assertEqual(self.run_cli("lessons", "--check"), (0, "ok: 0 lessons, 0 watching, 0 ideas\n"))

    def test_missing_file(self):
        self.assertEqual(self.run_cli("lessons"), (0, "no lessons yet\n"))
        self.assertEqual(self.run_cli("lessons", "--all"), (0, "no lessons yet\n"))
        self.assertEqual(self.run_cli("lessons", "--check"), (1, f"error: no lessons file at {self.path}\n"))
        other = Path(self.tmp.name) / "elsewhere.md"
        self.assertEqual(self.run_cli("lessons", "--check", str(other)),
                         (1, f"error: no lessons file at {other}\n"))

    def test_check_names_the_given_file(self):
        other = Path(self.tmp.name) / "draft.md"
        other.write_text("## Watching\n- [W1] A.\n")
        code, out = self.run_cli("lessons", "--check", str(other))
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith(f"{other}:2: W1: no seen list"), out)

    def test_audit_learning_check_prints_the_file_as_given(self):
        Path("x.md").write_text("## Watching\n- [W1] A.\n")
        code, out = self.run_cli("lessons", "--check", "./x.md")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("./x.md:2: W1: no seen list"), out)
        self.assertEqual(self.run_cli("lessons", "--check", "./gone.md"),
                         (1, "error: no lessons file at ./gone.md\n"))

    def test_path(self):
        home = quasar.quasar_home()
        self.root.rename(Path(self.tmp.name) / "moved")      # no folder for this repository
        self.assertEqual(self.run_cli("lessons", "--path"), (0, f"{self.path}\n"))
        self.assertFalse(self.root.exists())
        self.assertEqual(list(home.iterdir()), [])

    def test_modes_are_exclusive(self):
        for argv in (["--check", "--path"], ["--path", "--all"], ["--all", "--check"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as cm:
                self.run_cli("lessons", *argv)
            self.assertEqual(cm.exception.code, 2)

    def test_list_does_not_show_lessons_file(self):
        self.write(VALID)
        code, out = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertEqual([line.split("\t")[0] for line in out.splitlines()],
                         ["alpha", "beta", "gamma", "notes"])
        self.assertNotIn("lessons", out)


if __name__ == "__main__":
    unittest.main()
