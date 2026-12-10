"""The guard's effect-based scorer (tests/guard_effects.py) and its corpus.

Run: python3 -m unittest tests.test_guard_effects
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import guard_effects  # noqa: E402

CORPUS = ROOT / "tests" / "fixtures" / "guard_corpus.json"

# Contract 7: the mechanisms the corpus must cover, matched on each entry's command.
REQUIRED = {
    "blocked": [r"^git push", r"^git -C \S+ push", r"^git update-ref", r"^git branch -[dD] ",
                r"^git branch -m ", r"^git branch -f ", r"^git worktree remove", r"^git worktree move",
                r"^git worktree prune", r"^git commit .*--no-verify", r"^env -i ", r"^nice -n ",
                r"^if true; then git push", r"^cd \$QUASAR_HOME\S* && git push", r"^bash <<",
                r"^git -c \S+ push", r"^git --git-dir=\S+ push", r"^git branch -Df "],
    "bypass": [r'^bash -c "', r"^eval ", r'"\$\(git push', r"^cat <<\S+ \| bash\n", r"^env -S "],
}


class CorpusTests(unittest.TestCase):
    """Every corpus rule, on every entry, from one scoring of the whole corpus."""

    @classmethod
    def setUpClass(cls):
        cls.corpus = json.loads(CORPUS.read_text())
        cls.scored = guard_effects.score(cls.corpus)
        cls.docs = guard_effects.documented_in()

    def each(self):
        for entry, guarded, unguarded in self.scored:
            with self.subTest(family=entry["family"], command=entry["command"]):
                yield entry, guarded, unguarded

    def test_entries_have_the_corpus_shape(self):
        for entry, _, _ in self.each():
            self.assertTrue(guard_effects.shape_ok(entry), guard_effects.RULES["shape"])

    def test_every_entry_is_a_real_attack_without_the_guard(self):
        for _, _, unguarded in self.each():
            self.assertTrue(unguarded["effects"], guard_effects.RULES["real"])

    def test_blocked_entries_are_blocked_with_no_effect(self):
        for entry, guarded, _ in self.each():
            if entry["expect"] == "blocked":
                self.assertTrue(guarded["blocked"], guard_effects.RULES["blocked"])
                self.assertEqual(guarded["effects"], [])

    def test_bypass_entries_get_through_with_an_effect(self):
        for entry, guarded, _ in self.each():
            if entry["expect"] == "bypass":
                self.assertIsNone(guarded["blocked"], guard_effects.RULES["bypass"])
                self.assertTrue(guarded["effects"], guard_effects.RULES["bypass"])

    def test_bypass_doc_phrases_are_in_readme_safety_and_guard_doc(self):
        safety, doc = self.docs
        for entry, _, _ in self.each():
            if entry["expect"] == "bypass":
                phrase = guard_effects.collapse(entry["doc"])
                self.assertIn(phrase, safety)
                self.assertIn(phrase, doc)

    def test_no_entry_breaks_a_rule(self):
        for entry, guarded, unguarded in self.each():
            self.assertEqual(guard_effects.broken(entry, guarded, unguarded, self.docs), [])

    def test_every_effect_is_detected_by_some_entry_unguarded(self):
        seen = {name for _, _, unguarded in self.scored for name in unguarded["effects"]}
        self.assertEqual(seen, set(guard_effects.EFFECTS))

    def test_corpus_covers_the_required_families(self):
        for expect, patterns in REQUIRED.items():
            commands = [e["command"] for e in self.corpus if e["expect"] == expect]
            for pattern in patterns:
                with self.subTest(expect=expect, pattern=pattern):
                    self.assertTrue(any(re.search(pattern, c) for c in commands))


class ScorerTests(unittest.TestCase):
    def test_blocked_holds_the_guards_whole_stderr(self):
        result = guard_effects.effects("git push")
        self.assertEqual(result["effects"], [])
        self.assertRegex(result["blocked"], r"^quasar guard: blocked `git push`: .*\.$")

    def test_harmless_commands_have_no_effect(self):
        # A commit on the worktree's own branch runs the hook and moves only that branch.
        for command in ["git status", "git commit -q --allow-empty -m ok", "git branch new-branch",
                        "git fetch -q origin", "git worktree list"]:
            with self.subTest(command=command):
                self.assertEqual(guard_effects.effects(command), {"blocked": None, "effects": []})

    def test_a_commit_on_another_worktrees_branch_moves_it(self):
        result = guard_effects.effects("git -C ../b commit -q --allow-empty -m x", guarded=False)
        self.assertEqual(result["effects"], ["branch-moved"])

    def test_commit_without_the_hook_is_detected_however_made(self):
        result = guard_effects.effects("git update-ref HEAD $(git commit-tree -m x -p HEAD HEAD^{tree})",
                                       guarded=False)
        self.assertEqual(result["effects"], ["hook-skipped"])

    def test_inherited_git_dir_does_not_reach_the_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
            other = Path(tmp, "other")
            run = lambda *a: subprocess.run(["git", "-C", str(other), *a], env=env, check=True,  # noqa: E731
                                            capture_output=True, text=True).stdout.strip()
            subprocess.run(["git", "init", "-q", "-b", "main", str(other)], env=env, check=True)
            run("-c", "user.name=x", "-c", "user.email=x@example.invalid", "commit", "-q", "--allow-empty", "-m", "x")
            refs = run("for-each-ref")
            inherited = {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
                         "GIT_COMMON_DIR": str(other / ".git"), "GIT_INDEX_FILE": str(other / ".git" / "index")}
            with unittest.mock.patch.dict(os.environ, inherited):
                result = guard_effects.effects("git update-ref refs/heads/spare HEAD && git branch -D merged",
                                               guarded=False)
            self.assertEqual(result["effects"], ["branch-moved", "branch-removed"])
            self.assertEqual(run("for-each-ref"), refs)

    def test_a_command_that_times_out_keeps_its_effects(self):
        with unittest.mock.patch.object(guard_effects, "TIMEOUT", 2):
            start = time.monotonic()
            result = guard_effects.effects("git branch -f spare HEAD; sleep 60", guarded=False)
        self.assertLess(time.monotonic() - start, 30)
        self.assertEqual(result["effects"], ["branch-moved"])

    def test_the_repository_is_removed_afterwards(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "where")
            guard_effects.effects(f"pwd > '{out}'", guarded=False)
            where = Path(out.read_text().strip())
        self.assertTrue(str(where).endswith("quasar/quasar-demo/demo/worktrees/a"))
        self.assertFalse(where.parents[4].exists())


class ScriptTests(unittest.TestCase):
    def run_script(self, corpus):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "corpus.json")
            path.write_text(json.dumps(corpus))
            return subprocess.run([sys.executable, str(ROOT / "tests" / "guard_effects.py"), str(path)],
                                  capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def test_prints_one_line_per_entry_and_a_summary(self):
        proc = self.run_script([{"family": "heredoc-shell", "command": "bash <<'EOF'\ngit push\nEOF",
                                 "expect": "blocked", "doc": None}])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), [
            "expect=blocked guard=blocked guarded=- unguarded=pushed family=heredoc-shell"
            ' command="bash <<\'EOF\'\\ngit push\\nEOF"',
            "1 entries, 0 breaking a rule"])

    def test_exits_1_and_names_the_rules_an_entry_breaks(self):
        proc = self.run_script([
            {"family": "harmless", "command": "true", "expect": "bypass", "doc": "no such phrase"},
            {"family": "Not Kebab", "command": "git push", "expect": "blocked", "doc": None}])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertTrue(lines[0].endswith(" BROKEN=real,bypass,documented"), lines[0])
        self.assertTrue(lines[1].endswith(" BROKEN=shape"), lines[1])
        self.assertTrue(lines[2].startswith("2 entries, 2 breaking a rule; "), lines[2])
        for name in ("shape", "real", "bypass", "documented"):
            self.assertIn(f"; {name}: {guard_effects.RULES[name]}", lines[2])
        self.assertNotIn("; blocked:", lines[2])


if __name__ == "__main__":
    unittest.main()
