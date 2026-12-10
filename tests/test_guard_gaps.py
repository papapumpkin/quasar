"""The guard gaps closed after PR 208, each blocked case beside the legitimate forms that stay allowed.

Run: python3 -m unittest tests.test_guard_gaps
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from quasar_core import guard  # noqa: E402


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



class RefWriteTests(GuardCase):
    """The git commands that write a named branch directly, or push, beside the everyday forms."""

    def test_copying_over_a_branch_is_blocked(self):
        self.assert_blocked(["git branch -C quasar-phases/demo/a spare", "git branch -qC a b", "git branch -vC a b",
                             "git branch -C a", "git branch --copy --force a b", "git branch -cf a b",
                             "git -C ../b branch -C a b"])

    def test_copying_to_a_new_branch_is_allowed(self):
        self.assert_allowed(["git branch -c spare copied", "git branch --copy spare copied", "git branch -qc a b",
                             "git branch --cop a b", "git branch --no-copy topic", "git -C ../b branch -c a b"])

    def test_creating_or_resetting_a_branch_is_blocked(self):
        self.assert_blocked(["git checkout -B spare", "git checkout -qB spare HEAD", "git checkout -fB spare",
                             "git checkout -B quasar-phases/demo/a", "git checkout -B spare -- README",
                             "git switch -C merged", "git switch -qC merged", "git switch --force-create merged",
                             "git switch --force-create=merged", "git switch --force-c merged",
                             "git switch --force-cr=merged", "git switch --forc merged",
                             "git worktree add -B spare ../c", "git worktree add -fB spare ../c HEAD",
                             "git worktree add --lock -B spare ../c"])

    def test_resets_after_global_options_are_blocked(self):
        self.assert_blocked([f"git {g} {sub}" for g in ("-C ../b", "-c k=v", "--git-dir=.git", "--work-tree .")
                             for sub in ("checkout -B spare", "switch -C spare", "worktree add -B spare ../c")])

    def test_new_branches_and_ordinary_checkouts_are_allowed(self):
        self.assert_allowed(["git checkout -b topic", "git checkout -b topic HEAD~1", "git checkout -qb topic",
                             "git checkout spare", "git checkout -- README", "git checkout HEAD~1 -- README",
                             "git checkout -f spare", "git checkout --orphan=fresh", "git checkout -- -B",
                             "git switch -c topic", "git switch --create topic", "git switch --create=topic",
                             "git switch --force quasar/demo", "git switch -f spare", "git switch --no-force-create x",
                             "git switch -c -B", "git switch --detach HEAD~1", "git worktree add ../c",
                             "git worktree add -b topic ../c", "git worktree add -b -B ../c",
                             "git worktree add --detach ../c HEAD", "git worktree list", "git -C ../b checkout -b x"])

    def test_the_reset_reason_names_the_alternatives(self):
        for cmd in ["git checkout -B spare", "git switch -C spare", "git worktree add -B spare ../c"]:
            with self.subTest(cmd=cmd):
                reason = guard.violation(cmd, self.WT)
                for alternative in ["git checkout -b", "git switch -c", "git reset"]:
                    self.assertIn(alternative, reason)

    def test_fetching_or_pulling_into_a_branch_is_blocked(self):
        self.assert_blocked(["git fetch . HEAD:spare", "git fetch origin main:main", "git fetch origin +main:main",
                             "git fetch origin +main:refs/heads/main", "git fetch . 'HEAD:spare'",
                             "git fetch origin '+refs/heads/*:refs/heads/*'", "git fetch origin a:refs/remotes/o/a b:b",
                             "git fetch -q origin main:spare", "git fetch --prune origin main:spare",
                             "git fetch https://example.invalid/r.git main:spare", "git fetch --no-multiple o a:b",
                             "git -C ../b fetch . HEAD:spare", "git pull . HEAD:spare", "git pull origin main:spare",
                             "git pull --rebase origin +main:refs/heads/main", "git pull -q origin 'main:spare'"])

    def test_refmaps_into_a_branch_are_blocked(self):
        self.assert_blocked(["git fetch --refmap=+refs/heads/*:refs/heads/* origin main",
                             "git fetch --refmap +refs/heads/*:refs/heads/* origin main",
                             "git fetch --refmap='refs/heads/*:refs/heads/*' origin main",
                             "git fetch --refm=main:spare origin main", "git pull --refmap=main:spare origin main"])

    def test_update_head_ok_is_blocked(self):
        self.assert_blocked(["git fetch --update-head-ok origin", "git fetch -u origin", "git fetch -pu origin",
                             "git fetch -up origin", "git fetch --update-h origin", "git fetch --update-head origin",
                             "git fetch --update- origin", "git fetch --no-update-head-ok -u origin"])

    def test_ordinary_fetches_and_pulls_are_allowed(self):
        self.assert_allowed(["git fetch", "git fetch origin", "git fetch -q origin", "git fetch --prune origin",
                             "git fetch -p origin", "git fetch origin main", "git fetch origin main:",
                             "git fetch origin main:refs/remotes/origin/main", "git fetch origin '^refs/heads/x'",
                             "git fetch origin +refs/heads/*:refs/remotes/origin/*", "git fetch --tags origin",
                             "git fetch origin refs/tags/v1:refs/tags/v1", "git fetch origin tag v1", "git fetch --all",
                             "git fetch --multiple origin git@example.invalid:o/r.git", "git fetch -m origin upstream",
                             "git fetch https://example.invalid/r.git main", "git fetch --update-shallow origin",
                             "git fetch --update-s origin", "git fetch -u --no-update-head-ok origin",
                             "git fetch -j 2 origin", "git fetch -o u:v origin", "git -c fetch.prune=true fetch origin",
                             "git fetch --refmap=+refs/heads/*:refs/remotes/origin/* origin main",
                             "git fetch --refmap= origin main", "git pull", "git pull origin main",
                             "git pull --rebase origin quasar/demo", "git pull -s ours origin main",
                             "git pull --ff-only origin refs/heads/main:refs/remotes/origin/main"])

    def test_push_plumbing_is_blocked(self):
        self.assert_blocked(["git send-pack ../origin.git HEAD:refs/heads/x", "git send-pack --dry-run ../o.git x",
                             "git send-pack", "git -C ../b send-pack ../o.git x",
                             "git http-push https://example.invalid/r.git HEAD", "git http-push --dry-run x y",
                             "git http-push"])

    def test_reading_about_push_plumbing_is_allowed(self):
        # Every send-pack and http-push pushes, so their neighbours are commands that only name them.
        self.assert_allowed(["git help send-pack", "git help http-push", "git log --grep=send-pack",
                             "git commit -m 'git send-pack and git http-push are blocked'",
                             "git ls-remote ../origin.git", "git grep -n http-push"])

    def test_writes_branch_reads_the_refspec_destination(self):
        cases = {"HEAD:spare": True, "+main:main": True, "a:refs/heads/b": True, "+refs/heads/*:refs/heads/*": True,
                 "main": False, "main:": False, "^refs/heads/x": False, "a:refs/remotes/o/a": False,
                 "refs/tags/v1:refs/tags/v1": False, "a:refs/notes/x": False}
        self.assertEqual({spec: guard.writes_branch(spec) for spec in cases}, cases)

    def test_git_options_reads_the_new_subcommands(self):
        self.assertEqual(guard.git_options("checkout", words("-qB spare HEAD")),
                         ([("-q", None), ("-B", "spare")], ["HEAD"]))
        self.assertEqual(guard.git_options("switch", words("--force-c=merged -f")),
                         ([("--force-create", "merged"), ("-f", None)], []))
        self.assertEqual(guard.git_options("fetch", words("-pu -j2 --refmap x origin a:b")),
                         ([("-p", None), ("-u", None), ("-j", "2"), ("--refmap", "x")], ["origin", "a:b"]))
        self.assertEqual(guard.git_options("worktree", words("add -fB spare ../c")),
                         ([("-f", None), ("-B", "spare")], ["add", "../c"]))


class HookConfigTests(GuardCase):
    """Configuration that turns git hooks off, beside reads, unsets and every other key."""

    def test_git_config_writes_of_hooks_path_are_blocked(self):
        self.assert_blocked(["git config core.hooksPath /dev/null", "git config Core.HooksPath x",
                             "git config 'core.hooksPath' /dev/null", 'git config "core.hookspath" ""',
                             "git config --local core.hooksPath x", "git config --global core.hooksPath x",
                             "git config --system core.hooksPath x", "git config --worktree core.hooksPath x",
                             "git config --file .git/config core.hooksPath x", "git config -f .git/config core.hooksPath x",
                             "git config --file=.git/config core.hooksPath x", "git config --add core.hooksPath x",
                             "git config --ad core.hooksPath x", "git config --replace-all core.hooksPath x",
                             "git config --type path core.hooksPath x", "git config --bool core.hooksPath true",
                             "git config core.hooksPath x old", "git config set core.hooksPath x",
                             "git config set --local core.HooksPath x", "git config set --all core.hooksPath x",
                             "git config set --comment note core.hooksPath x", "git -C ../b config core.hooksPath x"])

    def test_git_config_reads_unsets_and_other_keys_are_allowed(self):
        self.assert_allowed(["git config core.hooksPath", "git config --get core.hooksPath",
                             "git config --get-all core.hooksPath", "git config --get-regexp hookspath",
                             "git config --show-origin core.hooksPath", "git config --get core.hooksPath x",
                             "git config get core.hooksPath", "git config get --all core.hooksPath",
                             "git config --unset core.hooksPath", "git config --unset-all core.hooksPath",
                             "git config unset core.hooksPath", "git config --list", "git config -l",
                             "git config list --show-origin", "git config user.name x",
                             "git config --local user.email x@example.invalid", "git config set user.name x",
                             "git config --file core.hooksPath user.name x", "git config -f core.hooksPath a.b c",
                             "git config --add remote.o.fetch +refs/heads/*:refs/remotes/o/*",
                             "git config core.editor true", "git config set core.hooksPathx x"])

    def test_hooks_path_on_the_git_command_line_is_blocked(self):
        self.assert_blocked(["git -c core.hooksPath=/dev/null commit -m x", "git -c core.HOOKSPATH= commit -m x",
                             "git -c core.hooksPath commit -m x", "git -c 'core.hooksPath=/dev/null' commit -m x",
                             "git -C ../b -c core.hooksPath=x commit -m y", "git -c user.name=x -c core.hooksPath=x am",
                             "git --config-env=core.hooksPath=NOHOOKS commit -m x",
                             "git --config-env core.hooksPath=NOHOOKS commit -m x",
                             "git --config-env='core.hooksPath=X' rebase main", "git -c core.hooksPath=x status"])

    def test_other_keys_on_the_git_command_line_are_allowed(self):
        self.assert_allowed(["git -c user.name=x commit -m y", "git -c core.editor=true commit --amend",
                             "git --config-env=user.name=NAME commit -m y", "git --config-env user.name=NAME log",
                             "git -c core.hooksPathx=x commit -m y", "git -c alias.st=status st",
                             "git log -c core.hooksPath=x"])

    def test_hooks_path_in_the_environment_is_blocked(self):
        self.assert_blocked(["GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=x git commit -m y",
                             "GIT_CONFIG_KEY_12=Core.HooksPath git commit -m y",
                             "GIT_CONFIG_KEY_3='core.hooksPath' git commit -m x",
                             """GIT_CONFIG_PARAMETERS="'core.hooksPath'='/dev/null'" git commit -m x""",
                             """GIT_CONFIG_PARAMETERS="'user.name'='x' 'core.hookspath'='y'" git log""",
                             "env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=x git commit -m y",
                             "env -i GIT_CONFIG_KEY_0=core.hooksPath make", "sudo GIT_CONFIG_KEY_0=core.hooksPath make",
                             "GIT_CONFIG_KEY_0=core.hooksPath make test", "export GIT_CONFIG_KEY_0=core.hooksPath",
                             "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath",
                             "export GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='x'\"",
                             "declare -x GIT_CONFIG_KEY_0=core.hooksPath", "typeset -x GIT_CONFIG_KEY_0=core.hooksPath",
                             "GIT_CONFIG_KEY_0=core.hooksPath", "GIT_CONFIG_KEY_0=core.hooksPath; export GIT_CONFIG_KEY_0",
                             "GIT_CONFIG_KEY_0=core.hooksPath; export GIT_CONFIG_KEY_0 GIT_CONFIG_COUNT=1"])

    def test_other_environment_settings_are_allowed(self):
        self.assert_allowed(["GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x git commit -m y",
                             "GIT_CONFIG_VALUE_0=core.hooksPath git log", "GIT_CONFIG_KEY_0=core.editor git commit",
                             """GIT_CONFIG_PARAMETERS="'user.name'='x'" git commit -m y""",
                             "env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x git commit -m y",
                             "export GIT_EDITOR=true", "export GIT_CONFIG_KEY_0", "export GIT_CONFIG_COUNT=1",
                             "declare -x GIT_CONFIG_KEY_0=user.name", "typeset -x GIT_TRACE=1", "GIT_TRACE=1 git status",
                             "GIT_CONFIG_NOSYSTEM=1 git log", "echo GIT_CONFIG_KEY_0=core.hooksPath",
                             "git commit -m 'GIT_CONFIG_KEY_0=core.hooksPath'"])

    def test_text_that_mentions_the_key_is_allowed(self):
        self.assert_allowed(["git commit -m 'set core.hooksPath to x'", "echo core.hooksPath",
                             "grep -rn hooksPath scripts", "git grep -n core.hooksPath", "git log --grep=hooksPath",
                             "git help config"])

    def test_the_reason_names_the_key(self):
        for cmd in ["git config core.hooksPath x", "git -c core.hooksPath=x commit", "GIT_CONFIG_KEY_0=core.hooksPath"]:
            with self.subTest(cmd=cmd):
                self.assertIn("core.hooksPath", guard.violation(cmd, self.WT))

    def test_git_options_reads_git_config(self):
        self.assertEqual(guard.git_options("config", words("--file f -t path --repl core.hooksPath x")),
                         ([("--file", "f"), ("-t", "path"), ("--replace-all", None)], ["core.hooksPath", "x"]))
        self.assertEqual(guard.git_options("config", words("set --value=v --comment c core.hooksPath x")),
                         ([("--value", "v"), ("--comment", "c")], ["set", "core.hooksPath", "x"]))

    def test_config_writes_finds_the_key_set(self):
        cases = {"core.hooksPath x": ["core.hooksPath"], "--add a.b c": ["a.b"], "set a.b c": ["a.b"],
                 "a.b": [], "--get a.b c": [], "--unset a.b c": [], "get a.b": [], "-l": [], "unset a.b": []}
        for args, keys in cases.items():
            with self.subTest(args=args):
                options, operands = guard.git_options("config", words(args))
                self.assertEqual(guard.config_writes([name for name, _ in options], operands), keys)


class WrapperTests(GuardCase):
    """Wrapper options with separate values, and env -S's string, read as the wrappers read them."""

    # Each wrapper long option that takes a separate value, with a value.
    LONG = ["env --unset X", "env --chdir /tmp", "env --argv0 x", "timeout --kill-after 5 10",
            "timeout --signal KILL 10", "nice --adjustment 5", "sudo --user root", "sudo --group staff",
            "sudo --host h", "sudo --prompt p", "sudo --chdir /tmp", "sudo --chroot /", "sudo --role r",
            "sudo --type t", "sudo --other-user u", "sudo --close-from 3", "sudo --command-timeout 9",
            "xargs --max-args 1", "xargs --max-lines 1", "xargs --max-procs 2", "xargs --delimiter x",
            "xargs --arg-file f", "xargs --max-chars 99", "xargs --process-slot-var V", "time --output f",
            "time --format x", "sudo --user=root", "xargs --max-args=1"]
    # Short bundles whose last letter takes the next word.
    BUNDLES = ["sudo -Eu root", "sudo -nEu root", "xargs -0n 1", "xargs -rtI {}", "env -iu X", "time -ao f"]

    def test_commands_after_wrapper_options_with_values_are_blocked(self):
        self.assert_blocked([f"{prefix} {cmd}" for prefix in self.LONG + self.BUNDLES
                             for cmd in ["git push", "git branch -D x", "git commit -n -m x"]])

    def test_harmless_commands_after_the_same_options_are_allowed(self):
        self.assert_allowed([f"{prefix} {cmd}" for prefix in self.LONG + self.BUNDLES
                             for cmd in ["git status", "git log --oneline", "git add .", "make"]])

    def test_env_split_strings_are_checked_as_commands(self):
        self.assert_blocked(["env -S 'git push'", "env -S'git push'", 'env -S "git push origin HEAD"',
                             "env --split-string='git branch -D x'", "env --split-string 'git push'",
                             "env -S 'FOO=1 git push'", "env -S '-i git push'", "env -iS 'git push'",
                             "env -S 'sudo -u root git push'", "env -S 'git' push", "/usr/bin/env -S 'git push'",
                             "env -S 'GIT_CONFIG_KEY_0=core.hooksPath git commit -m x'",
                             "env -S 'git -c core.hooksPath=x commit'", "sudo env -S 'git push'"])

    def test_harmless_env_split_strings_are_allowed(self):
        self.assert_allowed(["env -S 'git status'", "env -S'git status'", "env --split-string='git log --oneline'",
                             "env -S 'FOO=1 make'", "env -S 'git commit -m \"do not push\"'",
                             "env -S \"git grep '--no-verify'\"", "env -S ''", "env -S 'git status; git log'"])

    def test_strip_prefixes_returns_assignments_and_the_command(self):
        self.assertEqual(guard.strip_prefixes(words("A=1 env -u X -S 'B=2 git push' C=3 x")),
                         (["A=1", "B=2"], ["git", "push", "C=3", "x"]))
        self.assertEqual(guard.strip_prefixes(words("sudo -Eu root --chdir /tmp git log")), ([], ["git", "log"]))
        self.assertEqual(guard.strip_prefixes(words("X=1")), (["X=1"], []))


if __name__ == "__main__":
    unittest.main()
