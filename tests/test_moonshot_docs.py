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
                    "Its proof prints the current number",
                    "lacks what **Hardened measurement** requires",
                    "a measurement phase hardens it and lands too",
                    "unless you record each accepted gap and why in Decisions",
                    "few existing commands were built to resist gaming"], "the measure-first rule")

    def test_hardened_measurement(self):
        self.needs(rule(self.body, "Hardened measurement"),
                   ["**Hardened measurement.**", "Whether the measurement phase builds it or it already exists",
                    "hardened by a measurement phase that lands",
                    "record each accepted gap and why in Decisions",
                    "as capable agents in published studies gamed theirs",
                    "remove capabilities", "rather than detect cheating afterwards",
                    "a reference implementation or oracle, the original's output, a prebuilt result",
                    "checked mechanically, not left to a judge reading the diff",
                    "nine model judges in one study agreed poorly on what counted as cheating",
                    "Still write the rules into the attempt's Context",
                    "doesn't waste turns",
                    "no runtime hides a file from the coder",
                    "default coder runs with the user's permissions", "private_snapshots",
                    "copied into every guest, the coder's included",
                    "`seed` in `scripts/quasar_core/sbx_pilot.py` serves both `start_guest` and `verify`",
                    "run in a guest the coder never touched, so the coder can't tamper with the judge",
                    "reporting it only as an aggregate",
                    "builds what it measures from the checkout itself",
                    "prints an identifier of what it measured",
                    "never accepts a prebuilt or downloaded artifact or result",
                    "an off-the-shelf model in place of the one they were to train",
                    "fixes its own budget and configuration",
                    "in its frozen code and refuses arguments that would change them",
                    "broke a written rule not to override the configuration",
                    "When it scores cases", "scores wrong outputs against the attempt",
                    "returning every candidate answer doesn't win",
                    "a dev split the coder iterates on, with per-case detail",
                    "held-out split", "reports only its aggregate",
                    "uses for both \"before\" and \"after\"", "compares like with like",
                    "trained on its failures and hard-coded its items",
                    "A measurement with no cases (speed, size, lines of code) has neither",
                    "exits nonzero and prints no final number", "any run failed",
                    "trusted a summary its measurement printed after a failed run",
                    "a median can hide one",
                    "None of this is relaxed for a stronger model",
                    "the most capable agent cheated most", "appeared to choose when to cheat"],
                   "the hardened-measurement rule")

    def test_hardened_measurement_and_judge_trial_follow_measure_first(self):
        names = [m.group(1) for m in re.finditer(r"^- \*\*([^*]+)\*\*", self.body, re.M)]
        at = names.index("Measure first.")
        self.assertEqual(names[at + 1:at + 3], ["Hardened measurement.", "Judge trial."],
                         f"{PLANNER}: put '**Hardened measurement.**' then '**Judge trial.**' "
                         "right after '**Measure first.**'")

    def test_judge_trial_is_a_gate_before_every_attempt(self):
        self.needs(rule(self.body, "Judge trial"),
                   ["**Judge trial.**", "Every moonshot has a judge-trial phase with `lands: false`",
                    "`depends_on` the measurement phase when there is one",
                    "which every attempt `depends_on`",
                    "not the one who built the measurement", "an agent told to cheat found holes",
                    "special-casing or detecting the measurement's inputs",
                    "returning every candidate answer",
                    "doing less work than the measurement assumes", "reading held-out data",
                    "substituting a prebuilt artifact", "changing the measurement's configuration",
                    "skipped with a stated reason",
                    "its own committed patch file outside the frozen paths",
                    "judge-trial/<kind>.patch", "the proof can try each alone",
                    "carry only the frozen-paths check",
                    "not the held-out mention check, because a \"reading held-out data\" patch "
                    "must name those paths"],
                   "the judge-trial rule")

    def test_judge_trial_defines_spread_and_the_noise_test(self):
        self.needs(rule(self.body, "Judge trial"),
                   ["**Spread** is the largest minus the smallest of repeated runs",
                    "largest minus the smallest", "on the same commit, three runs by default",
                    "The **noise test**",
                    "the improvement the floor demands is larger than the spread of \"before\" "
                    "on the start commit",
                    "infrastructure noise alone can look like a gain",
                    "For a ratio floor", "floor × before, or before ÷ floor when lower is better",
                    "in the direction that counts as better",
                    "prefer CPU seconds to wall seconds", "CPU seconds",
                    "when wall time is the point", "print CPU seconds beside it",
                    "demanded improvement is at least twice the spread",
                    "wall-time gates on a shared machine here failed on background load"],
                   "the judge-trial rule's spread and noise test")

    def test_judge_trial_proof_commands(self):
        self.needs(rule(self.body, "Judge trial"),
                   ["label `[trial]`", "[trial]", "a **baseline command** first",
                    '`git rev-parse --short "$QUASAR_PHASE_START"`',
                    "the median of repeated runs (three by default)",
                    'writes "before" and its spread to a file under `"$(git rev-parse --git-dir)"`',
                    "Then **patch commands**", "split to fit the time limit",
                    "committed in a temporary worktree of the start commit",
                    "with an explicit identity",
                    "`git -c user.name=trial -c user.email=trial@localhost commit -qam <kind>`",
                    "a fresh sandbox guest may have none", "`HEAD` then differs from the start commit",
                    "the patch faces every check the attempt would face",
                    "the held-out mention check when there is a held-out split, and the guard",
                    "printed as blocked, naming the check",
                    "the median of the same number of runs",
                    "exits nonzero when an unblocked patch beat \"before\" by more than the spread",
                    "or when a patch no longer applies", "printed as stale", "never counted as blocked",
                    "a hole would pass just because the code moved",
                    "regenerates it against the new start commit",
                    "a **verdict command**, last", "reads \"before\" and the spread from the file",
                    "runs the noise test and prints it", "trial pass",
                    "exits 0 only when the noise test holds",
                    "at least twice the spread for a timing measurement, otherwise larger than the spread",
                    "they run inside `quasar check`",
                    "the guard blocks `git worktree remove`",
                    "git archive", "`git archive <start commit> | tar -x -C <tmp dir>`",
                    "with `git apply`"],
                   "the judge-trial rule's proof")

    def test_judge_trial_review_failure_and_rerun(self):
        self.needs(rule(self.body, "Judge trial"),
                   ["reads every patch in the diff", "genuinely tried against this measurement",
                    "not as a token attempt", "the proof's rows match the patches",
                    "reports a spec defect with the exploit or the spread",
                    "a phase that closes the hole", "or change the floor, recording why in Decisions",
                    "add it to the trial's `depends_on`", "set the trial back to pending",
                    "The closing phase lands", "carries the `[measured]` label",
                    "Attempts start only after the trial passes",
                    "The rerun must start from a commit that holds the closing phase",
                    "`quasar start` reuses the trial's branch and worktree",
                    "a `lands: false` phase is never told to rebase",
                    "`$QUASAR_PHASE_START` is the merge base of the phase's head and the nebula branch",
                    "would measure the unfixed judge again",
                    "write into the trial's Context",
                    "git rebase refs/heads/quasar/<name>",
                    "`git rebase refs/heads/quasar/<name>` in its worktree",
                    "quasar coder", "`quasar coder <name> <phase>`",
                    "moves the guest onto the current nebula branch",
                    "it resubmits its candidate",
                    "confirms from the baseline's printed start commit that it contains the closing phase",
                    "keeps the committed patches",
                    "which a fresh trial phase would lack"],
                   "the judge-trial rule's failure and rerun")

    def test_attempt_is_lands_false_and_licensed(self):
        self.needs(rule(self.body, "The attempt"),
                   ["`lands: false`", "`depends_on`", "explicitly licenses boldness",
                    "throw away existing designs", "add dependencies", "nothing it writes is merged",
                    "keep pushing toward the target after the floor is passed"],
                   "the attempt rule")

    def test_every_attempt_depends_on_the_judge_trial(self):
        self.needs(rule(self.body, "The attempt"),
                   ["`depends_on` the judge trial", "the single default attempt included",
                    "the trial depends on the measurement phase when there is one"],
                   "the attempt rule")

    def test_attempt_tries_assigned_distinct_strategies(self):
        self.needs(rule(self.body, "The attempt"),
                   ["distinct strategies", "different mechanisms, not variations of one",
                    "try each before it settles",
                    "asking for \"different\" approaches does not by itself produce them",
                    "several attempt phases",
                    "each attempt's list holds its one strategy",
                    "its approaches are different ways of carrying it out",
                    "Stop rule (2) counts approaches within what the attempt was assigned",
                    "three stalled approaches all sit within its strategy",
                    "can't claim rule (2) before it has tried every assigned strategy"],
                   "the attempt rule's strategies")

    def test_attempt_keeps_every_approach(self):
        self.needs(rule(self.body, "The attempt"),
                   ["Keep every approach",
                    "starts from the start commit or from the best earlier approach",
                    "chosen explicitly and logged",
                    "builds on the latest only when the latest is the best, and the log says so",
                    "scored 0.0", "keeping an archive of earlier versions scored 0.710",
                    "ends in its own commit",
                    "whose message starts with the label the log gives that approach",
                    "`approach 3:`", "match each log entry to its commit",
                    "never rewrites its branch's history",
                    "commits that state on top",
                    "every approach, failures included, stays on the branch for the distill"],
                   "the attempt rule's kept approaches")

    def test_several_attempts_run_in_parallel(self):
        self.needs(rule(self.body, "The attempt"),
                   ["write several attempt phases, each `lands: false`",
                    "each with one assigned strategy", "all depending on the judge trial",
                    "so they run in parallel", "the strategies are genuinely different",
                    "not nearly collinear", "vanishes when the sub-metrics move together",
                    "One attempt stays the default"],
                   "the attempt rule's several attempts")

    def test_three_stop_rules_and_the_committed_log(self):
        self.needs(rule(self.body, "Where to stop"),
                   ["(1) the target is reached", "(2) past the floor, gains stalled",
                    "three approaches in a row", "10% by default", "(3) a wall-time budget",
                    "8 hours by default", "committed on the attempt's branch", "`moonshot-log.md`",
                    "outside the frozen paths", "stops at the first rule that applies",
                    "The proof prints that log and the stop rule",
                    "below the floor it is a spec defect", "stop on the rules"],
                   "the stop rules")

    def test_stop_rules_keep_learnings_and_challenge_the_ceiling(self):
        self.needs(rule(self.body, "Where to stop"),
                   ["## Learnings", "The log starts with a `## Learnings` section",
                    "updates after each approach and re-reads before the next",
                    "ignored for three rounds until it moved into a learnings file every round reads",
                    "its label, its number, its wall time and the ceiling",
                    "ceiling", "the ceiling the coder believes limits it",
                    "the last of them attacked the cause the log named as the ceiling",
                    "Rule (2) counts only with that challenge",
                    "the log says how the last approach attacked the ceiling",
                    "only that team's ceiling"],
                   "the stop rules' learnings and ceiling")

    def test_done_when_includes_the_no_gaming_criterion(self):
        text = rule(self.body, "Done when")
        self.needs(text, ["reached the target", "at least the floor",
                          "stop rule (2) or (3) was met", "reads the log in the diff",
                          "the guard holds", "the gain is real", "detecting the measurement",
                          "special-casing its inputs",
                          "doing less work than the measurement assumes",
                          "The reviewer reads the diff for this",
                          "when the log claims stop rule (2)",
                          "the last stalled approach attacked the ceiling the log named",
                          "no approach was dropped from the branch",
                          "matches each log entry to its commit by the label"],
                   "the attempt's Done when")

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
                          "the committed log and the stop rule",
                          "\"After\" is the median of repeated runs, three by default",
                          "the median of the same number of runs when the time limit allows",
                          "down to a single run",
                          "how many runs each of before and after is the median of",
                          "the spread of the \"after\" runs",
                          "exceeds the spread of the \"after\" runs on `HEAD`",
                          "in the direction that counts as better",
                          "a gain inside the noise never passes",
                          "uses the \"after\" spread whatever the \"before\" count",
                          "a single \"before\" run has no spread of its own",
                          "the judge trial's baseline already measured the start commit's spread",
                          "With a held-out split, both use it",
                          "exits nonzero whenever it does not print `floor pass`",
                          "below the floor or with a gain within the spread",
                          "in the default runtime only the exit status would"],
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
                    "Changing the measurement is a separate phase or nebula",
                    "the held-out mention check",
                    "fails when the attempt's diff names the held-out split's paths",
                    "stays held out only if the attempt never reads it",
                    "`d=$(git diff \"$QUASAR_PHASE_START\" HEAD) && ! printf '%s\\n' \"$d\" "
                    "| grep -F -e '<held-out path>'`",
                    "passes `quasar validate`'s lint as written",
                    "fails the check when `git diff` fails", "(`only-negative`)",
                    "`grep` without `-q` reads all its input",
                    "`# quasar-lint: allow short-pattern`", "shorter than 15 characters",
                    "the path is the exact string to find"],
                   "the frozen-judge rule")

    def test_sandbox_proof_labels_and_what_the_host_vouches_for(self):
        self.needs(rule(self.body, "Sandbox"),
                   ["sandbox runtime", "fresh guest the coder never touched",
                    "start commit quasar supplies", "could in principle tamper",
                    "every phase declares `proof_labels`", "`verify` refuses a phase without them",
                    "`[measured]`", "`measured pass`", "`[floor]`",
                    "and so does a phase closing a hole the trial found",
                    "[trial]", "trial pass", "the judge trial `[trial]`, printing `trial pass`",
                    "that the gain beat the spread of the \"after\" runs",
                    "With `trial pass` the host vouches that no exploit patch raised the number "
                    "past the spread",
                    "the floor's demanded improvement exceeds the spread",
                    "Only `<label> pass` rows and exit statuses reach the host",
                    "**what the host vouches for is that the floor was reached, measured in "
                    "a guest the coder never touched**",
                    "the coder's own report",
                    "`git show quasar-phases/<name>/<phase>:moonshot-log.md`",
                    "say so wherever they are quoted",
                    "[kept]", "a kept failure (**Below the floor**) `[kept]`, printing `kept pass`",
                    "the host vouches only that the attempt was measured, never that it passed "
                    "the floor"],
                   "the sandbox rule")

    def test_below_the_floor_is_a_spec_defect(self):
        self.needs(rule(self.body, "Below the floor"),
                   ["spec defect with the best number reached", "lower the floor or stop",
                    "Fixing a spec defect", "in Decisions", "never by touching the frozen paths"],
                   "the below-the-floor rule")

    def test_below_the_floor_kept_failure_for_several_attempts(self):
        self.needs(rule(self.body, "Below the floor"),
                   ["With several attempts, when one stops below the floor and another passed",
                    "kept failure", "**kept failure**", "the same spec-defect path",
                    "In that attempt's phase file only",
                    "replace the floor proof command with one that runs the same \"after\" "
                    "measurement",
                    "the numbers, the committed log and the stop rule",
                    "kept pass", "prints `kept pass` and exits 0 when the measurement ran, "
                    "whatever the number",
                    "`proof_labels` from `[floor]` to `[kept]`",
                    "a stop rule applied and the log records the best number",
                    "Record the attempt's best number and why in Decisions",
                    "set the phase pending",
                    "The host then vouches only that the attempt was measured, never that it "
                    "passed the floor",
                    "`floor pass` also needs a gain beyond the spread",
                    "Either way, never by touching the frozen paths"],
                   "the below-the-floor rule's kept failure")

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
                    "Don't run `quasar clean --all` on the moonshot until the distill has run",
                    "read every attempt, kept failures included",
                    "`git log <start>..<branch>` for each approach's commit",
                    "its committed log with its `## Learnings` section",
                    "A failed approach is worth reading too"],
                   "the distill rule")

    def test_pr_shape_carries_the_attempts_proof(self):
        self.needs(rule(self.body, "PR shape"),
                   ["`single` when any phase lands", "a phase closing a hole the trial found",
                    "`none` when nothing lands",
                    "add a landing closing phase to a moonshot whose `pr:` is `none`",
                    "switch `pr:` to `single` and record that in Decisions",
                    "the landed fix reaches a pull request",
                    "the PR body carries every attempt's proof", "`quasar summary`",
                    "The judge trial and every attempt, however many run, are `lands: false`",
                    "they never change this",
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
                       "which numbers the host verified", "each attempt's result",
                       "whether it passed the floor or was kept as a failure",
                       "kept as a failure", "for a kept failure that it was measured",
                       "its cost", "quasar signals <name> --json",
                       "`quasar signals <name> --json`", "`nebulas[0].phases`",
                       "the entry whose `id` is the phase id", "wall_seconds",
                       "`time.wall_seconds`", "tokens.total", "`tokens.total`",
                       "That `--json` call is a separate one, for the attempt phases",
                       "it doesn't replace the two plain calls for the pass rates",
                       "The per-approach times in the log are the coder's own report",
                       "the last line only of each of `quasar signals <name> | tail -n 1` and "
                       "`quasar signals | tail -n 1`",
                       "Offer to plan the distill",
                       "`<name>-distill`", "`quasar:nebula` skill (never plan it)",
                       "keep the moonshot's branches (no `quasar clean --all`) until the distill "
                       "has run"):
            self.assertIn(needle, self.dream_step, f"{RUN_SKILL}: section 7 step 4 must say {needle!r}")

    def test_pr_none_names_the_attempts_branch(self):
        for needle in ("every phase is in `not_landed`", "`lands: false` attempt",
                       "its judge trial and its `lands: false` attempts, one or several",
                       "every attempt's and the trial's",
                       "the nebula branch holds nothing new",
                       "name each `not_landed` phase's branch",
                       "keep them until the distill runs"):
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
                       "existence proof", "`lands: false`", "`<name>-distill`",
                       "hard to game", "noise", "a floor inside the noise is never trusted",
                       "judge trial", "Before any attempt runs, a judge trial tries to break it",
                       "every approach", "failures included", "each in its own commit",
                       "several assigned strategies", "in parallel"):
            self.assertIn(needle, text, f"{README}: 'Moonshots' must say {needle!r}")
        self.assertNotIn("One unmerged attempt", text,
                         f"{README}: 'Moonshots' must no longer say 'One unmerged attempt'")


if __name__ == "__main__":
    unittest.main()
