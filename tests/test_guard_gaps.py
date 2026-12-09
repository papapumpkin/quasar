"""The guard gaps closed after PR 208, each blocked case beside the legitimate forms that stay allowed.

Run: python3 -m unittest tests.test_guard_gaps
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import guard  # noqa: E402


class GuardCase(unittest.TestCase):
    WT = "/tmp/qhome/r/demo/worktrees/a"

    def setUp(self):
        self._env = os.environ.get("QUASAR_HOME")
        os.environ["QUASAR_HOME"] = "/tmp/qhome"

    def tearDown(self):
        if self._env is None:
            os.environ.pop("QUASAR_HOME", None)
        else:
            os.environ["QUASAR_HOME"] = self._env

    def assert_blocked(self, commands):
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(guard.violation(cmd, self.WT))

    def assert_allowed(self, commands):
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.violation(cmd, self.WT))


def words(command):
    """The Words of a one-command line, as command_violation sees them."""
    [line] = guard.simple_commands(command)
    return line


class GitArgumentTests(GuardCase):
    """The guard reads git's global options, bundles, -n, abbreviations, `--` and quotes as git does."""

    # Every global option from `git -h`, in each form git accepts, then an unknown flag.
    GLOBALS = ["-C ../b", "-c k=v", "--git-dir=.git", "--git-dir .git", "--work-tree=.", "--work-tree .",
               "--namespace=x", "--namespace x", "--config-env=k=V", "--config-env k=V",
               "--attr-source=HEAD", "--attr-source HEAD", "--exec-path=/x", "--exec-path",
               "--html-path", "--man-path", "--info-path", "-p", "--paginate", "-P", "--no-pager",
               "--no-replace-objects", "--no-lazy-fetch", "--no-optional-locks", "--no-advice", "--bare",
               "--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs",
               "--no-such-option", "-C ../b -c k=v --no-pager"]
    GUARDED = ["push", "update-ref refs/heads/x HEAD", "branch -D x", "branch --force spare HEAD",
               "worktree remove ../c", "worktree prune", "commit --no-verify -m x", "commit -n -m x"]
    ORDINARY = ["status", "log", "commit -m x", "branch -v", "branch topic", "worktree list"]

    def test_guarded_subcommands_after_global_options_are_blocked(self):
        self.assert_blocked([f"git {g} {sub}" for g in self.GLOBALS for sub in self.GUARDED])

    def test_ordinary_subcommands_after_global_options_are_allowed(self):
        self.assert_allowed([f"git {g} {sub}" for g in self.GLOBALS for sub in self.ORDINARY])

    def test_split_git_reads_each_global_option_form(self):
        options, sub, rest = guard.split_git(words(
            "-C ../b -c k=v --git-dir .git --work-tree=. --exec-path --bare --nope push origin HEAD"))
        self.assertEqual(options, [("-C", "../b"), ("-c", "k=v"), ("--git-dir", ".git"),
                                   ("--work-tree", "."), ("--exec-path", None), ("--bare", None),
                                   ("--nope", None)])
        self.assertEqual((sub, rest), ("push", ["origin", "HEAD"]))
        self.assertEqual(guard.split_git([]), ([], "", []))

    def test_branch_flags_inside_a_bundle_are_blocked(self):
        shorts = sorted(f[1] for f in guard.BRANCH_FLAGS if not f.startswith("--"))
        self.assert_blocked([f"git branch -v{letter} x" for letter in shorts]
                            + [f"git branch -{letter}v x" for letter in shorts]
                            + ["git branch -Df x", "git branch -fD x", "git branch -dr origin/x",
                               "git branch -vM a b", "git branch -qf spare HEAD"])

    def test_bundles_without_branch_flags_are_allowed(self):
        # -u takes a value, so the rest of its bundle is the upstream, not more flags.
        self.assert_allowed(["git branch -vv", "git branch -avv", "git branch -ra", "git branch -qc a b",
                             "git branch -uorigin/dev", "git branch -u origin/dev"])

    def test_n_is_no_verify_for_commit_and_am(self):
        self.assert_blocked(["git commit -n -m x", "git commit -an -m x", "git commit -nm x",
                             "git commit -anm x", "git commit --amend -n", "git am -n", "git am -3n",
                             "git am -n mbox"])

    def test_n_stays_allowed_where_it_means_something_else(self):
        # -m takes the rest of its bundle or the next word: `-amn` and `-m -n` are messages.
        self.assert_allowed(["git commit -amn", "git commit -m -n", "git commit -a -m n", "git am -3",
                             "git merge -n topic", "git rebase -n main", "git cherry-pick -n HEAD",
                             "git revert -n HEAD", "git clean -n", "git add -n .", "git log -n 3"])

    def test_git_options_expands_bundles_and_takes_values(self):
        options, operands = guard.git_options("commit", words("-anm x --no-veri --file=f -S -- -n"))
        self.assertEqual(options, [("-a", None), ("-n", None), ("-m", "x"), ("--no-verify", None),
                                   ("--file", "f"), ("-S", None)])
        self.assertEqual(operands, ["-n"])
        self.assertEqual(guard.git_options("commit", words("-Skey -m msg -C HEAD path")),
                         ([("-S", "key"), ("-m", "msg"), ("-C", "HEAD")], ["path"]))
        self.assertEqual(guard.git_options("worktree", words("remove --force ../c")),
                         ([("--force", None)], ["remove", "../c"]))

    def test_delete_merged_is_blocked_unless_a_dry_run(self):
        self.assert_blocked(["git branch --delete-merged origin/x", "git branch --delete-merged=origin/x",
                             "git branch --delete-m origin/x", "git branch --delete-merged origin/x --dry-run --no-dry-run",
                             "git branch --dry-run --delete-merged x --no-dry", "git branch -v --delete-merged x"])

    def test_delete_merged_dry_runs_are_allowed(self):
        self.assert_allowed(["git branch --delete-merged origin/x --dry-run",
                             "git branch --dry-run --delete-merged=origin/x",
                             "git branch --delete-merged x --no-dry-run --dry-run",
                             "git branch --delete-merged x --dry"])

    def test_abbreviated_guarded_options_are_blocked(self):
        # --for and --delet are ambiguous: git rejects them, and the guard reads the guarded option.
        self.assert_blocked(["git branch --forc spare HEAD", "git branch --for spare HEAD",
                             "git branch --mov a b", "git branch --mo a b", "git branch --delet x",
                             "git branch --dele x", "git commit --no-verif -m x", "git commit --no-veri -m x",
                             "git commit --no-ver -m x", "git rebase --no-verif main", "git merge --no-verif x",
                             "git am --no-veri", "git pull --no-verif", "git cherry-pick --no-veri HEAD"])

    def test_abbreviations_of_other_options_are_allowed(self):
        self.assert_allowed(["git branch --form short", "git branch --merg main", "git branch --no-forc topic",
                             "git branch --no-force topic", "git branch --no-mov", "git branch --cop a b",
                             "git commit --verb -m x", "git commit --veri -m x", "git commit --verify -m x",
                             "git merge --no-verify-sig x", "git pull --no-verify-signatures",
                             "git fetch --no-verbose origin", "git fetch --no-ver origin"])

    def test_options_before_double_dash_are_read(self):
        self.assert_blocked(["git commit --no-verify -- file", "git commit -n -- file", "git branch -D -- x"])

    def test_words_after_double_dash_are_operands(self):
        self.assert_allowed(["git grep -- --no-verify", "git log -- --no-verify", "git commit -m x -- -n",
                             "git branch --list -- -D", "git log --grep=--no-verify"])

    def test_quoted_values_of_unquoted_options_are_read(self):
        self.assert_blocked(['git --git-dir="$d" push', "git --git-dir='x' push", "git -c 'k=v' push",
                             'git branch --delete-merged="x"', "git commit -m'x' -n", "git branch -D 'x'"])

    def test_quoted_option_names_are_data(self):
        self.assert_allowed(["git branch '-D' x", "git branch -'D' x", 'git branch "--force" x',
                             "git commit -m '--no-verify'", "git grep '--no-verify'", "git commit -m x '-n'",
                             "git commit -m 'do not push'", "git branch --list 'quasar/*'"])

    def test_words_keep_quoted_text_and_where_quoting_starts(self):
        [line] = guard.simple_commands("""git commit -m 'a; b' --git-dir="$d" '' -'n'""")
        self.assertEqual(line, ["git", "commit", "-m", "a; b", "--git-dir=$d", "", "-n"])
        self.assertEqual([w.quoted_at for w in line], [None, None, None, 0, 10, None, 1])
        self.assertEqual([w.quoted for w in line], [False, False, False, True, True, False, True])
        self.assertEqual(guard.simple_commands("a 'x|y'| b"), [["a", "x|y"], ["b"]])


if __name__ == "__main__":
    unittest.main()
