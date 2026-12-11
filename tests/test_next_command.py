"""Tests for scripts/quasar_core/scheduler.py and `quasar.py next`. Run: python3 -m unittest discover tests"""

import hashlib
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_quasar import Fixture, phase  # noqa: E402

from quasar_core import core  # noqa: E402
from quasar_core import experiment  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import ledger  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import proof_runs  # noqa: E402
from quasar_core import review_records  # noqa: E402
from quasar_core import scheduler  # noqa: E402


def sha(n):
    return hashlib.sha1(str(n).encode()).hexdigest()


A, B, C = sha(1), sha(2), sha(3)


def P(pid, *deps, lands=True):
    return {"id": pid, "depends_on": list(deps), "lands": lands}


def start(pid, spec="s1"):
    return {"event": "start", "phase": pid, "spec_hash": spec}


def check(pid, s, ok=True):
    return {"event": "check", "phase": pid, "sha": s, "ok": ok, "failed": [] if ok else ["checks"]}


def review(pid, s, verdict):
    return {"event": "review", "phase": pid, "sha": s, "verdict": verdict, "round": 1}


def numbered(pid, s, rnd, *failed):
    """A failed review recorded with --report, its failing Done when items `failed`."""
    return {**review(pid, s, "fail"), "round": rnd, "failed_done_when": list(failed)}


def land(pid, s, outcome):
    return {"event": "land", "phase": pid, "sha": s, "outcome": outcome}


def setst(pid, status):
    return {"event": "set", "phase": pid, "status": status, "note": None}


def agent(pid, role):
    return {"event": "agent", "phase": pid, "role": role, "agent_id": "a1"}


def passed(pid, s=A):
    return [start(pid), check(pid, s), review(pid, s, "pass"), land(pid, s, "landed")]


class NextCommandRuleTests(unittest.TestCase):
    def kinds(self, phases, events):
        return [(a["action"], a["phase"], a["sha"]) for a in scheduler.next_actions(phases, events)]

    def one(self, events, pid="p"):
        return scheduler.next_actions([P(pid)], events)[0]

    def test_next_command_start_and_blocked(self):
        self.assertEqual(self.kinds([P("a"), P("b", "a")], []),
                         [("start", "a", None), ("blocked", "b", None)])

    def test_next_command_wait(self):
        for events in ([start("p")], [start("p"), setst("p", "running")],
                       [start("p"), check("p", A, ok=False)]):
            self.assertEqual(self.one(events)["action"], "wait", events)

    def test_next_command_review_after_check(self):
        a = self.one([start("p"), check("p", A)])
        self.assertEqual((a["action"], a["sha"]), ("review", A))
        a = self.one([start("p"), check("p", A), review("p", A, "fail"), check("p", B)])
        self.assertEqual((a["action"], a["sha"]), ("review", B))

    def test_next_command_land_after_pass(self):
        a = self.one([start("p"), check("p", A), review("p", A, "pass")])
        self.assertEqual((a["action"], a["sha"]), ("land", A))
        a = self.one([start("p"), check("p", B), review("p", A, "pass")])
        self.assertEqual((a["action"], a["sha"]), ("land", A))

    def test_next_command_fix(self):
        a = self.one([start("p"), check("p", A), review("p", A, "fail")])
        self.assertEqual((a["action"], a["sha"]), ("fix", A))

    def test_next_command_fifth_failed_review_gives_review_cap(self):
        events = [start("p")]
        for i in range(core.REVIEW_CAP):
            events += [check("p", sha(10 + i)), review("p", sha(10 + i), "fail")]
            want = "review-cap" if i + 1 >= core.REVIEW_CAP else "fix"
            self.assertEqual(self.one(events)["action"], want, i)
        self.assertIn(f"{core.REVIEW_CAP} reviews", self.one(events)["say"])

    def test_next_command_review_cap_resets_after_new_spec_hash(self):
        fails = [e for i in range(core.REVIEW_CAP - 1)
                 for e in (check("p", sha(i)), review("p", sha(i), "fail"))]
        last = [check("p", C), review("p", C, "fail")]
        same = [start("p", "s1")] + fails + [start("p", "s1")] + last
        self.assertEqual(self.one(same)["action"], "review-cap")
        fixed = [start("p", "s1")] + fails + [start("p", "s2")] + last
        self.assertEqual(self.one(fixed)["action"], "fix")
        back = [start("p", "s1")] + fails + [start("p", "s2"), start("p", "s1")] + last
        self.assertEqual(self.one(back)["action"], "fix")

    def test_next_command_pass_then_new_checked_sha_lands(self):
        a = self.one([start("p"), check("p", A), review("p", A, "pass"), check("p", B)])
        self.assertEqual((a["action"], a["sha"]), ("land", B))

    def test_next_command_behind_rebase_then_land_without_review(self):
        events = [start("p"), check("p", A), review("p", A, "pass"), land("p", A, "behind")]
        a = self.one(events)
        self.assertEqual((a["action"], a["sha"], a["command"]), ("rebase", A, None))
        a = self.one(events + [check("p", B)])
        self.assertEqual((a["action"], a["sha"]), ("land", B))

    def test_next_command_needs_review_gives_review(self):
        events = [start("p"), check("p", A), review("p", A, "pass"), land("p", A, "behind"),
                  check("p", B), land("p", B, "needs-review")]
        a = self.one(events)
        self.assertEqual((a["action"], a["sha"]), ("review", B))
        a = self.one(events + [review("p", B, "pass")])
        self.assertEqual((a["action"], a["sha"]), ("land", B))

    def test_next_command_spec_defect_then_pending_then_start(self):
        events = [start("p"), check("p", A), setst("p", "spec-defect")]
        a = self.one(events)
        self.assertEqual((a["action"], a["command"]), ("fix-spec", "quasar set <name> p pending"))
        a = self.one(events + [setst("p", "pending")])
        self.assertEqual((a["action"], a["command"]), ("start", "quasar start <name> p"))
        self.assertEqual(self.one(events + [setst("p", "pending"), start("p", "s2")])["action"], "wait")
        self.assertEqual(self.one(events + [start("p", "s2")])["action"], "wait")

    def test_next_command_done(self):
        for outcome in ("landed", "passed-no-land"):
            a = self.one(passed("p")[:-1] + [land("p", A, outcome)])
            self.assertEqual((a["action"], a["sha"], a["command"], a["say"]), ("done", A, None, None))

    def test_next_command_lands_false_phase_unblocks_its_dependent(self):
        phases = [P("spike", lands=False), P("use", "spike")]
        events = passed("spike")[:-1]
        self.assertEqual(self.kinds(phases, events), [("land", "spike", A), ("blocked", "use", None)])
        events.append(land("spike", A, "passed-no-land"))
        self.assertEqual(self.kinds(phases, events), [("done", "spike", A), ("start", "use", None)])

    def test_next_command_phase_added_mid_run(self):
        events = passed("a") + [start("b"), check("b", B)]
        phases = [P("a"), P("b", "a"), P("new", "a"), P("later", "b")]
        self.assertEqual(self.kinds(phases, events),
                         [("done", "a", A), ("review", "b", B), ("start", "new", None),
                          ("blocked", "later", None)])

    def test_next_command_final_review_before_and_after_reviewer(self):
        phases = [P("a"), P("b")]
        events = passed("a") + [agent("-", "reviewer")] + passed("b", B)
        final = scheduler.next_actions(phases, events)[-1]
        self.assertEqual((final["action"], final["phase"]), ("final-review", "-"))
        self.assertEqual(final["command"], "quasar agent <name> - reviewer <agent-id>")
        self.assertIn("nebula mode", final["say"])
        events += [agent("b", "reviewer"), agent("-", "dreamer"), agent("-", "reviewer")]
        final = scheduler.next_actions(phases, events)[-1]
        self.assertEqual(final, scheduler.next_actions(phases, events[:-3])[-1])
        self.assertIn("Wait for a live final reviewer", final["say"])
        self.assertEqual(len(scheduler.next_actions(phases, events[:4])), 2)

    def test_next_command_ignores_unknown_events_keys_and_phases(self):
        events = [{"event": "start", "phase": "p"}, {"event": "mystery", "phase": "p"},
                  agent("p", "coder"), check("other", B), {"phase": "p"},
                  {**check("p", A), "extra": 1, "ts": "x"}]
        a = self.one(events)
        self.assertEqual((a["action"], a["sha"]), ("review", A))

    def test_next_command_every_kind_has_its_command_and_say(self):
        name, pid = "neb", "p"
        cases = {
            "start": ([], "quasar start neb p", "coder agent with fresh context"),
            "wait": ([start(pid)], None, "fresh coder"),
            "check": ([{**start(pid), "coder_runtime": "sbx"},
                       {"event": "candidate-submitted", "phase": pid, "sha": A}],
                      "quasar check neb p", None),
            "review": ([start(pid), check(pid, A)],
                       f"quasar review neb p {A} pass|fail --report <file>", "new reviewer agent with fresh context"),
            "land": ([start(pid), check(pid, A), review(pid, A, "pass")],
                     f'quasar land neb p {A} --note "<the coder\'s Handoff text>" '
                     '--friction "<the coder\'s Friction text>"', None),
            "fix": ([start(pid), check(pid, A), review(pid, A, "fail")], None,
                    "blocking findings in reviews/p.md, with the nebula's `## Constraints` section verbatim"),
            "repeat-fail": ([start(pid), check(pid, A), numbered(pid, A, 1, 2), check(pid, B),
                             numbered(pid, B, 2, 2)], None,
                            "Done when D2 failed in both reviews/p/001.md and reviews/p/002.md"),
            "review-cap": ([start(pid)] + [review(pid, A, "fail")] * core.REVIEW_CAP, None,
                           "spec-defect"),
            "rebase": ([start(pid), check(pid, A), review(pid, A, "pass"), land(pid, A, "behind")],
                       None, "git rebase refs/heads/quasar/neb"),
            "fix-spec": ([setst(pid, "spec-defect")], "quasar set neb p pending", "set the phase pending"),
            "done": (passed(pid), None, None),
        }
        seen = set()
        for kind, (events, command, say) in cases.items():
            a = scheduler.next_actions([P(pid)], events, name)[0]
            self.assertEqual(a["action"], kind)
            self.assertEqual(set(a), {"action", "phase", "sha", "command", "say"})
            self.assertEqual(a["command"], command, kind)
            if say is None:
                self.assertIsNone(a["say"], kind)
            else:
                self.assertIn(say, a["say"], kind)
            seen.add(kind)
        blocked = scheduler.next_actions([P("a"), P("b", "a")], [], name)[1]
        self.assertEqual((blocked["action"], blocked["command"]), ("blocked", None))
        self.assertIn("a", blocked["say"])
        mismatch = scheduler.with_state([self.one([start(pid)])], {pid: "passed"}, name)[0]
        self.assertEqual((mismatch["action"], mismatch["command"]), ("check-state", None))
        self.assertIn("follow the run skill", mismatch["say"])
        seen |= {"blocked", "check-state", "final-review"}
        self.assertEqual(seen, set(scheduler.ACTIONS))
        fix = scheduler.next_actions([P(pid)], cases["fix"][0], name, isolated=True)[0]
        self.assertEqual(fix["command"], 'quasar coder neb p --guidance '
                                         '"<blocking findings and the nebula\'s ## Constraints>"')
        for kind in scheduler.ACTIONS:
            filled = scheduler.action(kind, pid, A, name, deps="a", fails=5, derived="running",
                                      status="passed", items="D1", reviews="reviews/p/001.md")
            for value in (filled["command"], filled["say"]):
                self.assertNotIn(str(Path.home()), value or "")
                self.assertFalse((value or "").startswith("/"))

    def repeat_fail_ledger(self, *between, first=(2, 3), second=(3,)):
        """Two failed numbered reviews of p, the events `between` separating them."""
        return [start("p"), check("p", A), numbered("p", A, 1, *first), *between,
                check("p", B), numbered("p", B, 2, *second)]

    def test_next_command_repeat_fail_when_two_failures_in_a_row_share_an_item(self):
        a = self.one(self.repeat_fail_ledger(first=(1, 2, 3), second=(3, 1)))
        self.assertEqual((a["action"], a["sha"], a["command"]), ("repeat-fail", B, None))
        print(f"\nrepeat-fail say: {a['say']}", end="")
        self.assertIn("Done when D1, D3 failed in both reviews/p/001.md and reviews/p/002.md", a["say"])
        self.assertIn("replacement coder with fresh context", a["say"])
        self.assertIn("`## Constraints`", a["say"])
        self.assertEqual(scheduler.STATUS_OF["repeat-fail"], "running")
        self.assertEqual(scheduler.text([a]), f"repeat-fail p {B[:10]}: {a['say']}\n")

    def test_next_command_repeat_fail_needs_a_shared_item(self):
        for first, second in (((1, 2), (3,)), ((), (3,)), ((2,), ())):
            a = self.one(self.repeat_fail_ledger(first=first, second=second))
            self.assertEqual(a["action"], "fix", (first, second))

    def test_next_command_repeat_fail_not_across_a_pass(self):
        events = self.repeat_fail_ledger(review("p", A, "pass"), first=(3,), second=(3,))
        self.assertEqual(self.one(events)["action"], "fix")
        events = [start("p"), check("p", A), numbered("p", A, 1, 3), check("p", B),
                  {**review("p", B, "pass"), "round": 2, "failed_done_when": []},
                  check("p", C), numbered("p", C, 3, 3)]
        self.assertEqual(self.one(events)["action"], "fix")

    def test_next_command_repeat_fail_not_across_a_start_that_resets_the_count(self):
        resets = {"spec": start("p", "s2"), "nebula": {**start("p"), "nebula_hash": "n2"},
                  "review_reset": {**start("p"), "review_reset": True},
                  "checkpoint": {**start("p"), "review_count": 1}}
        for why, event in resets.items():
            events = self.repeat_fail_ledger(event)
            if why == "nebula":
                events[0] = {**events[0], "nebula_hash": "n1"}
            self.assertEqual(self.one(events)["action"], "fix", why)

    def test_next_command_repeat_fail_kept_across_set_agent_and_same_spec_start(self):
        for between in ([setst("p", "running")], [agent("p", "coder")], [start("p")],
                        [{**start("p"), "review_reset": False}],
                        [setst("p", "running"), start("p"), agent("p", "coder")]):
            self.assertEqual(self.one(self.repeat_fail_ledger(*between))["action"], "repeat-fail",
                             between)

    def test_next_command_repeat_fail_ignores_reviews_without_failed_done_when(self):
        past = [start("p"), check("p", A), review("p", A, "fail"), check("p", B), review("p", B, "fail")]
        self.assertEqual(self.one(past)["action"], "fix")
        mixed = [start("p"), check("p", A), review("p", A, "fail"), check("p", B), numbered("p", B, 2, 3)]
        self.assertEqual(self.one(mixed)["action"], "fix")

    def test_next_command_repeat_fail_review_cap_takes_precedence(self):
        events = [start("p")]
        for i in range(core.REVIEW_CAP):
            events += [check("p", sha(10 + i)), numbered("p", sha(10 + i), i + 1, 4)]
            want = ("review-cap" if i + 1 >= core.REVIEW_CAP else "repeat-fail" if i else "fix")
            self.assertEqual(self.one(events)["action"], want, i)

    def test_next_command_repeat_fail_isolated_names_items_and_rounds(self):
        for isolated, events in ((True, self.repeat_fail_ledger()),
                                 (False, [{**start("p"), "coder_runtime": "sbx"},
                                          *self.repeat_fail_ledger()[1:]])):
            a = scheduler.next_actions([P("p")], events, "neb", isolated=isolated)[0]
            self.assertEqual(a["action"], "repeat-fail")
            self.assertEqual(a["command"], 'quasar coder neb p --guidance '
                                           '"<findings of both reviews and the nebula\'s Constraints>"')
            self.assertIn("Done when D3 failed in both reviews/p/001.md and reviews/p/002.md", a["say"])
            self.assertIn("starts with fresh context", a["say"])
            line = scheduler.text([a])
            print(f"\nisolated repeat-fail: {line}", end="")
            self.assertIn(a["command"], line)
            self.assertIn("reviews/p/002.md", line)

    def test_next_command_with_state_replaces_mismatches(self):
        phases = [P("a"), P("b", "a"), P("c")]
        actions = scheduler.next_actions(phases, passed("a") + [start("b")])
        statuses = {"a": "passed", "b": "running", "c": "pending"}
        self.assertEqual(scheduler.with_state(actions, statuses), actions)
        got = scheduler.with_state(actions, {**statuses, "b": "spec-defect"})
        self.assertEqual([a["action"] for a in got], ["done", "check-state", "start"])
        self.assertIn("running", got[1]["say"])
        self.assertIn("spec-defect", got[1]["say"])
        done = scheduler.next_actions([P("a")], passed("a"))
        self.assertEqual([a["action"] for a in scheduler.with_state(done, {"a": "passed"})],
                         ["done", "final-review"])
        self.assertEqual([a["action"] for a in scheduler.with_state(done, {"a": "running"})],
                         ["check-state"])

    def test_next_command_text_omits_done_and_blocked(self):
        actions = scheduler.next_actions([P("a"), P("b"), P("c", "b")],
                                         passed("a") + [start("b"), check("b", B)], "neb")
        self.assertEqual(scheduler.text(actions),
                         f"review b {B[:10]}: quasar review neb b {B} pass|fail --report <file>\n")


# A run shaped like a real one: two phases in parallel, one lands first, the other
# is behind, rebases, needs a new review, then a third phase and the final review.
REPLAY_PHASES = [P("probe"), P("report"), P("docs", "probe", "report")]
REPLAY = [
    start("probe"), start("report"), agent("probe", "coder"), agent("report", "coder"),
    check("probe", A), check("report", B, ok=False), check("report", B),
    review("probe", A, "pass"), review("report", B, "fail"), land("probe", A, "landed"),
    check("report", sha(4)), review("report", sha(4), "pass"), land("report", sha(4), "behind"),
    check("report", sha(5)), land("report", sha(5), "needs-review"),
    review("report", sha(5), "pass"), land("report", sha(5), "landed"),
    start("docs"), check("docs", C), review("docs", C, "pass"), land("docs", C, "landed"),
    agent("-", "reviewer"),
]


def brief(event):
    parts = [event["event"], event["phase"]]
    for key in ("sha", "ok", "verdict", "outcome", "status", "role"):
        if key in event and event[key] is not None:
            parts.append(event[key][:7] if key == "sha" else str(event[key]))
    return " ".join(parts)


class NextCommandReplayTests(unittest.TestCase):
    def test_next_command_replay(self):
        lines = []
        for i in range(len(REPLAY) + 1):
            actions = scheduler.next_actions(REPLAY_PHASES, REPLAY[:i], "demo")
            shown = ", ".join(f"{a['action']} {a['phase']}" + (f"@{a['sha'][:7]}" if a["sha"] else "")
                              for a in actions)
            lines.append(f"{i:2} {brief(REPLAY[i - 1]) if i else '(no events)':<32} -> {shown}")
        print("\n" + "\n".join(lines))
        self.assertLess(len(lines), 80)
        steps = [[a["action"] for a in scheduler.next_actions(REPLAY_PHASES, REPLAY[:i])]
                 for i in range(len(REPLAY) + 1)]
        self.assertEqual(steps[0], ["start", "start", "blocked"])
        self.assertEqual(steps[13][1], "rebase")
        self.assertEqual(steps[14][1], "land")      # rebased: no new review
        self.assertEqual(steps[15][1], "review")    # needs-review
        self.assertEqual(steps[17], ["done", "done", "start"])
        self.assertEqual(steps[21], ["done", "done", "done", "final-review"])
        final = scheduler.next_actions(REPLAY_PHASES, REPLAY)[-1]
        self.assertIn("Wait for a live final reviewer", final["say"])


class NextCommandCliTests(Fixture):
    def snapshot(self, d):
        return {str(p.relative_to(d)): (p.read_bytes(), p.stat().st_mtime_ns)
                if p.is_file() else (None, None) for p in sorted(d.rglob("*"))}

    def cli(self, *argv, code=0):
        actual, out = self.run_cli(*argv)
        self.assertEqual(actual, code, out)
        return out

    def test_audit_run_recovery(self):
        cli = self.cli

        def next_text():
            return cli("next", "demo")

        skill = flat(RUN_SKILL)
        recovery = skill_section(skill, "2")
        self.assertIn("`quasar status <name> --handoff <phase>`", recovery)
        self.assertIn("`quasar agent <name> <phase> coder <agent-id>`", recovery)
        self.assertIn("resolve or preserve its edits", recovery)
        self.assertIn("Wait for its report before trying to land again", recovery)
        self.assertIn("`rebase_in_progress: true`", recovery)
        self.assertIn("`git rebase --continue`", recovery)
        self.assertIn("`git rebase --continue`", flat("agents/coder.md"))
        self.assertIn("A PASS is required for publication", skill_section(skill, "5"))

        d = self.write_nebula([phase("prep"), phase("p", deps=["prep"])])
        self.pass_phase("prep", "prep.txt", note="Synthetic dependency handoff")
        started = self.start("p")
        self.assertEqual(started["branch"], "quasar-phases/demo/p")
        head = self.commit_in(started["worktree"], "patch.txt")
        cli("check", "demo", "p")
        cli("agent", "demo", "p", "coder", "historical")
        report = Path(started["scratch"]) / "review.md"
        report.write_text("FAIL\nRestore the synthetic example.\n")
        cli("review", "demo", "p", head, "fail", "--report", str(report))
        for spec_path, original, updated, diagnostic in (
            (started["spec"], "Do p.", "Revised phase goal.", "phase file"),
            (started["nebula_md"], "Demonstrate the scheduler.", "Revised nebula goal.", "nebula.md"),
        ):
            path = Path(spec_path)
            accepted = path.read_text()
            pending = next_text()
            self.assertTrue(pending.startswith("fix p "))
            path.write_text(accepted.replace(original, updated))
            before = self.snapshot(d)
            error = cli("status", "demo", "--handoff", "p", code=1)
            self.assertIn(diagnostic, error)
            self.assertIn("changed after the phase started", error)
            self.assertEqual(next_text(), pending)
            self.assertEqual(self.snapshot(d), before)
            path.write_text(accepted)
        print("handoff: unaccepted phase and nebula specs refused with fix unchanged")

        for kind, instruction in (("fix", "reviews/p.md"), ("rebase", "git rebase refs/heads/quasar/demo")):
            before = self.snapshot(d)
            handoff = json.loads(cli("status", "demo", "--handoff", "p"))
            self.assertEqual(handoff["start"], started)
            self.assertFalse(handoff["rebase_in_progress"])
            self.assertEqual(handoff["dependency_notes"], {"prep": "Synthetic dependency handoff"})
            self.assertIn("Restore the synthetic example.", Path(handoff["review"]).read_text())
            line = next_text()
            self.assertTrue(line.startswith(f"{kind} p {head[:10]}: "), line)
            self.assertIn(instruction, line)
            self.assertIn("If none is live", line)
            self.assertIn("quasar status demo --handoff p", line)
            self.assertEqual(self.snapshot(d), before)
            print(line.replace(head[:10], "<commit>").strip())
            cli("agent", "demo", "p", "coder", f"replacement-{kind}")
            self.assertEqual(next_text(), line)
            if kind == "fix":
                ledger.record(d, land("p", head, "behind"))

        other = self.write_nebula([phase("foreign")], "other")
        foreign_state = other / "state.json"
        for branch in (started["branch"], started["nebula_branch"]):
            foreign_state.write_text(json.dumps({
                "phases": {"foreign": {"status": "running", "branch": branch}},
            }))
            before, other_before = self.snapshot(d), self.snapshot(other)
            error = cli("status", "demo", "--handoff", "p", code=1)
            self.assertIn(f"branch {branch} has conflicting ownership", error)
            self.assertIn("resolve the branch ownership records", error)
            self.assertEqual((self.snapshot(d), self.snapshot(other)), (before, other_before))
        foreign_state.unlink()
        print("handoff: conflicting phase and nebula branch ownership refused with state unchanged")

        with mock.patch.object(gitops, "_is_repo_worktree", return_value=False):
            error = cli("status", "demo", "--handoff", "p", code=1)
            self.assertIn("restore the recorded phase worktree", error)

        # Land refuses edits before changing state or the pending land action.
        cli("review", "demo", "p", head, "pass")
        dirty = Path(started["worktree"]) / "patch.txt"
        old_bytes = dirty.read_bytes()
        dirty.write_text("Preserve this edit.\n")
        state_files = (d / "state.json", d / ledger.LEDGER_FILE)
        before = [path.read_bytes() for path in state_files]
        self.assertIn("worktree has tracked changes",
                      cli("land", "demo", "p", head, code=1))
        self.assertEqual([path.read_bytes() for path in state_files], before)
        self.assertEqual(dirty.read_text(), "Preserve this edit.\n")
        self.assertTrue(next_text().startswith("land p "))
        print("dirty land: resolve or preserve tracked edits before another land attempt")
        dirty.write_bytes(old_bytes)
        cli("land", "demo", "p", head)
        final = next_text()
        self.assertIn("Wait for a live final reviewer", final)
        self.assertIn("A PASS is required for publication", final)
        cli("agent", "demo", "-", "reviewer", "historical-final")
        cli("agent", "demo", "-", "reviewer", "replacement-final")
        self.assertEqual(next_text(), final)
        print(final.strip())

    def test_audit_run_recovery_after_an_interrupted_rebase(self):
        cli = self.cli

        for backend in ("merge", "apply"):
            with self.subTest(rebase_backend=backend):
                name = f"interrupted-rebase-{backend}"
                folder = self.write_nebula([phase("p"), phase("onto")], name)
                info = self.start("p", name)
                wt = Path(info["worktree"])

                def git(*args, code=0):
                    proc = subprocess.run(["git", *args], cwd=wt, capture_output=True, text=True,
                                          stdin=subprocess.DEVNULL, timeout=30)
                    self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
                    return proc.stdout.strip()

                checked = self.commit_in(wt, "README.md", "Phase change.\n")
                cli("check", name, "p")
                cli("review", name, "p", checked, "pass")
                self.pass_phase("onto", "README.md", name=name)
                cli("land", name, "p", checked, code=core.EXIT_BEHIND)
                pending = cli("next", name)
                self.assertTrue(pending.startswith("rebase p "))
                self.assertIn("git rebase --continue", pending)

                git("rebase", f"--{backend}", info["nebula_branch"], code=1)
                self.assertEqual(git("symbolic-ref", "--quiet", "HEAD", code=1), "")
                gitdir = Path(git("rev-parse", "--absolute-git-dir"))
                head_name = gitdir / f"rebase-{backend}" / "head-name"
                self.assertEqual(head_name.read_text().strip(), f"refs/heads/{info['branch']}")
                self.assertTrue(git("ls-files", "-u", "--", "README.md"))
                (wt / "preserve.txt").write_text("Keep this untracked file.\n")

                def rebase_snapshot():
                    return self.snapshot(wt), self.snapshot(gitdir), self.snapshot(folder)

                before = rebase_snapshot()
                handoff = json.loads(cli("status", name, "--handoff", "p"))
                self.assertTrue(handoff["rebase_in_progress"])
                self.assertEqual(handoff["start"], info)
                self.assertEqual(cli("next", name), pending)
                self.assertEqual(rebase_snapshot(), before)

                (wt / "README.md").write_text("Resolved phase and integration edits.\n")
                git("add", "README.md")
                git("-c", "core.editor=true", "rebase", "--continue")
                self.assertEqual(git("symbolic-ref", "HEAD"), f"refs/heads/{info['branch']}")
                git("switch", "--detach", checked)
                before = rebase_snapshot()
                error = cli("status", name, "--handoff", "p", code=1)
                self.assertIn("recorded phase branch", error)
                self.assertEqual(rebase_snapshot(), before)
                unrelated = f"unrelated-{backend}"
                git("switch", "-c", unrelated)
                git("rebase", f"--{backend}", info["nebula_branch"], code=1)
                self.assertEqual(head_name.read_text().strip(), f"refs/heads/{unrelated}")
                before = rebase_snapshot()
                error = cli("status", name, "--handoff", "p", code=1)
                self.assertIn("recorded phase branch", error)
                self.assertEqual(rebase_snapshot(), before)
                print(f"rebase --{backend}: handoff left worktree, index and ledger untouched, "
                      "then rebase --continue restored the phase branch. Unrelated detached states refused.")

    def test_audit_run_recovery_counts_failed_reviews_across_restarts(self):
        cli = self.cli

        for label, legacy, edit, missing in (
            ("new shared-spec change", False, "shared", ()),
            ("new unchanged restart", False, "same", ()),
            ("new Decisions-only edit", False, "decisions", ()),
            ("legacy shared-spec change", True, "shared", ()),
            ("legacy unchanged restart", True, "same", ()),
            ("legacy Decisions-only edit", True, "decisions", ()),
            ("legacy unknown shared hash and count", True, "shared", ("nebula_hash", "fails_since_start")),
            ("legacy unknown phase hash and count", True, "same", ("spec_hash", "fails_since_start")),
            ("legacy unknown hashes and count", True, "same", ("spec_hash", "nebula_hash", "fails_since_start")),
            ("legacy changed phase without state hash or count", True, "phase", ("spec_hash", "fails_since_start")),
        ):
            with self.subTest(label=label):
                name = label.lower().replace(" ", "-")
                folder = self.write_nebula([phase("p")], name)
                info = self.start("p", name)
                sha_ = self.commit_in(info["worktree"], "example.txt")
                cli("check", name, "p")
                for _ in range(core.REVIEW_CAP - 1):
                    cli("review", name, "p", sha_, "fail")
                if legacy:
                    path = folder / ledger.LEDGER_FILE
                    events = ledger.read_ledger(folder)
                    events[0].pop("nebula_hash")
                    events[0].pop("review_reset")
                    path.write_text("".join(json.dumps(e) + "\n" for e in events))
                if missing:
                    path = folder / "state.json"
                    state = json.loads(path.read_text())
                    for key in missing:
                        state["phases"]["p"].pop(key)
                    path.write_text(json.dumps(state))
                spec = folder / "nebula.md"
                if edit == "shared":
                    spec.write_text(spec.read_text().replace("Demonstrate the scheduler.", "New shared guidance."))
                elif edit == "decisions":
                    spec.write_text(spec.read_text() + "\n- A synthetic decision.\n")
                elif edit == "phase":
                    phase_spec = Path(info["spec"])
                    phase_spec.write_text(phase_spec.read_text().replace("Do p.", "Updated phase goal."))
                self.start("p", name)
                self.assertEqual(json.loads(cli("next", name, "--json"))[0]["action"], "wait")
                reset = edit == "phase" or (edit == "shared" and "nebula_hash" not in missing)
                baseline = self.phase_state(folder, "p").get("fails_since_start", 0)
                self.assertEqual(baseline, 0 if reset else core.REVIEW_CAP - 1)
                if reset or missing:
                    self.assertNotIn("checked_sha", self.phase_state(folder, "p"))
                    cli("check", name, "p")
                review_output = cli("review", name, "p", sha_, "fail", code=0 if reset else core.EXIT_CAP)
                reported = f"failed review 1 of {core.REVIEW_CAP}" if reset else (
                    f"failed review {core.REVIEW_CAP} times")
                self.assertIn(reported, review_output)
                events = ledger.read_ledger(folder)
                restart = next(e for e in reversed(events) if e["event"] == "start")
                self.assertIs(restart["review_reset"], reset)
                if legacy and not reset:
                    self.assertEqual(restart["review_count"], baseline)
                action = json.loads(cli("next", name, "--json"))[0]["action"]
                fails = review_records.failed_reviews(events)
                expected = ("fix", 1) if reset else ("review-cap", core.REVIEW_CAP)
                self.assertEqual((action, fails), expected)
                self.assertEqual(self.phase_state(folder, "p")["fails_since_start"], fails)
                print(f"{label}: wait -> {action}, failed reviews={fails}")

    def test_audit_run_recovery_of_a_legacy_accepted_shared_edit(self):
        cli = self.cli

        # The old CLI accepted a shared edit and saved the reset in phase state,
        # but its start event recorded only the unchanged phase hash.
        name = "legacy-accepted-shared-edit"
        folder = self.write_nebula([phase("p")], name)
        info = self.start("p", name)
        checked = self.commit_in(info["worktree"], "example.txt")
        cli("check", name, "p")
        for _ in range(core.REVIEW_CAP - 1):
            cli("review", name, "p", checked, "fail")
        spec = folder / "nebula.md"
        spec.write_text(spec.read_text().replace("Demonstrate the scheduler.", "Accepted shared guidance."))
        self.start("p", name)
        self.assertNotIn("fails_since_start", self.phase_state(folder, "p"))
        events = ledger.read_ledger(folder)
        for event in events:
            if event["event"] == "start":
                event.pop("nebula_hash")
                event.pop("review_reset")
        (folder / ledger.LEDGER_FILE).write_text("".join(json.dumps(e) + "\n" for e in events))
        self.start("p", name)
        self.assertEqual(json.loads(cli("next", name, "--json"))[0]["action"], "wait")
        check_output = cli("check", name, "p")
        self.assertIn("all checks pass", check_output)
        self.assertIn("failed review 1 of 5", cli("review", name, "p", checked, "fail"))
        events = ledger.read_ledger(folder)
        checkpoint = next(e for e in reversed(events) if e["event"] == "start")
        self.assertFalse(checkpoint["review_reset"])
        self.assertEqual(checkpoint["review_count"], 0)
        action = json.loads(cli("next", name, "--json"))[0]["action"]
        self.assertEqual((action, review_records.failed_reviews(events)), ("fix", 1))
        cases, _ = experiment.ledger_next_cases(name, [P("p")], events + [check("p", B)])
        (migration,) = [case for case in cases if case["label"] == "fix"]
        self.assertIsNone(experiment.case_problem(migration))
        self.assertIn("review_count=0", migration["data"]["prompt"])
        self.assertEqual(review_records.failed_reviews(migration["data"]["events"]), 1)
        self.assertEqual(experiment.ARMS["next"]({}, migration)["output"], {"label": "fix"})
        print("legacy previously accepted shared edit: wait -> fix, failed reviews=1, replay=fix")

        for reset, expected in ((False, 2), (True, 1)):
            if reset:
                spec.write_text(spec.read_text().replace("Accepted shared guidance.", "Later shared guidance."))
                self.start("p", name)
                self.assertTrue(ledger.read_ledger(folder)[-1]["review_reset"])
            path = folder / "state.json"
            state = json.loads(path.read_text())
            for key in ("spec_hash", "nebula_hash", "fails_since_start"):
                state["phases"]["p"].pop(key, None)
            path.write_text(json.dumps(state))
            self.start("p", name)
            self.assertEqual(self.phase_state(folder, "p").get("fails_since_start", 0), expected - 1)
            cli("check", name, "p")
            self.assertIn(f"failed review {expected} of {core.REVIEW_CAP}",
                          cli("review", name, "p", checked, "fail"))
            action = json.loads(cli("next", name, "--json"))[0]["action"]
            fails = review_records.failed_reviews(ledger.read_ledger(folder))
            self.assertEqual((action, fails), ("fix", expected))
            boundary = "recorded reset" if reset else "migration checkpoint"
            print(f"mixed history recovered from {boundary}: wait -> {action}, failed reviews={fails}")

        # Classify and sanitize replay cases using the same spec boundaries.
        specs = [P("p")]
        first = {**start("p"), "nebula_hash": "shared-1", "private": "/synthetic/path"}
        second = {**start("p"), "nebula_hash": "shared-2", "review_reset": True}
        failing = [check("p", A), review("p", A, "fail")]
        events = [first] + failing * core.REVIEW_CAP + [second] + failing + [check("p", B)]
        cases, _ = experiment.ledger_next_cases("demo", specs, events)
        by_label = {case["label"]: case for case in cases}
        for label, fails in (("review-cap", core.REVIEW_CAP), ("fix", 1)):
            case = by_label[label]
            self.assertIsNone(experiment.case_problem(case))
            saved = case["data"]["events"]
            self.assertNotIn("private", saved[0])
            self.assertEqual(saved[0]["nebula_hash"], "shared-1")
            self.assertEqual(review_records.failed_reviews(saved), fails)
            self.assertEqual(experiment.ARMS["next"]({}, case)["output"], {"label": label})
        self.assertIn(second, by_label["fix"]["data"]["events"])
        print("experiment replay: shared hashes and reset retained, review-cap=5, fix=1")

    def test_revoked_cleanup_restart_review(self):
        for rejected_source in (True, False):
            name = "revoked-source" if rejected_source else "unrelated-rejection"

            def cli(*argv, code=0):
                actual, out = self.run_cli(argv[0], name, *argv[1:])
                self.assertEqual(actual, code, out)
                return out

            def expect_action(expected, sha):
                action = json.loads(cli("next", "--json"))[0]
                self.assertEqual((action["phase"], action["action"], action["sha"]),
                                 ("patch", expected, sha))
                return action["action"]

            with self.subTest(scenario=name):
                self.write_nebula([phase("patch"), phase("advance"),
                                   phase("advance-again")], name)
                self.start("patch", name)
                cli("clean", "--all")
                info = self.start("patch", name)
                wt = info["worktree"]
                older = self.commit_in(wt, "older.txt")
                cli("check", "patch")
                cli("review", "patch", older, "pass")
                source = self.commit_in(wt, "patch.txt")
                cli("check", "patch")
                cli("review", "patch", source, "pass")
                cli("review", "patch", source if rejected_source else older, "fail")
                if not rejected_source:
                    cli("check", "patch")
                    before_behind = expect_action("review", source)
                self.pass_phase("advance", "advance.txt", name=name)
                cli("land", "patch", source, code=core.EXIT_BEHIND)
                behind = expect_action("rebase", source)
                subprocess.run(["git", "rebase", info["nebula_branch"]], cwd=wt,
                               check=True, capture_output=True)
                rebased = gitops.git("rev-parse", "HEAD", cwd=wt)
                self.assertNotEqual(source, rebased)
                neb = nebula_store.Nebula(name)
                self.assertEqual(proof_runs.phase_changes(neb, source), proof_runs.phase_changes(neb, rebased))
                cli("check", "patch")
                if rejected_source:
                    revoked = expect_action("review", rebased)
                    cli("land", "patch", rebased, code=core.EXIT_REVIEW)
                    cli("review", "patch", rebased, "pass")
                    cli("check", "patch")
                    restored = expect_action("land", rebased)
                    print(f"{name} (older pass exists): {behind} -> {revoked} -> {restored}")
                else:
                    reusable = expect_action("land", rebased)
                    changed = self.commit_in(wt, "changed.txt")
                    cli("check", "patch")
                    cli("land", "patch", changed, code=core.EXIT_REVIEW)
                    cli("check", "patch")
                    needs_review = expect_action("review", changed)
                    self.pass_phase("advance-again", "advance-again.txt", name=name)
                    cli("land", "patch", changed, code=core.EXIT_BEHIND)
                    first_behind = expect_action("rebase", changed)
                    cli("land", "patch", changed, code=core.EXIT_BEHIND)
                    repeated_behind = expect_action("rebase", changed)
                    subprocess.run(["git", "rebase", info["nebula_branch"]], cwd=wt,
                                   check=True, capture_output=True)
                    changed_rebased = gitops.git("rev-parse", "HEAD", cwd=wt)
                    self.assertNotEqual(changed, changed_rebased)
                    cli("check", "patch")
                    still_needs_review = expect_action("review", changed_rebased)
                    self.start("patch", name)
                    same_spec_start = ledger.read_ledger(neb.dir)[-1]
                    self.assertEqual(same_spec_start["event"], "start")
                    self.assertFalse(same_spec_start["review_reset"])
                    cli("check", "patch")
                    after_start = expect_action("review", changed_rebased)
                    cli("review", "patch", changed_rebased, "pass")
                    cli("check", "patch")
                    renewed = expect_action("land", changed_rebased)

                    # Return to the original approval, then reject its rebased target
                    # before another behind event can obscure that rejection.
                    def reset(sha):
                        subprocess.run(["git", "reset", "--hard", sha], cwd=wt,
                                       check=True, capture_output=True)

                    target = gitops.git("rev-parse", "HEAD^", cwd=wt)
                    self.assertEqual(proof_runs.phase_changes(neb, source), proof_runs.phase_changes(neb, target))
                    reset(source)
                    cli("check", "patch")
                    cli("review", "patch", source, "pass")
                    reset(target)
                    cli("review", "patch", target, "fail")
                    reset(source)
                    cli("land", "patch", source, code=core.EXIT_BEHIND)
                    reset(target)
                    cli("check", "patch")
                    rejected = expect_action("review", target)
                    cli("land", "patch", target, code=core.EXIT_REVIEW)
                    print(f"{name}: {before_behind} -> {behind} -> {reusable}")
                    print(f"needs-review, two behind outcomes, rebase/check, same-spec start/check, fresh pass/check: "
                          f"{needs_review} -> {first_behind} -> {repeated_behind} -> "
                          f"{still_needs_review} -> {after_start} -> {renewed}")
                    print(f"rejected landing SHA with approved source: {rejected}")

                    spec = Path(info["spec"])
                    spec.write_text(spec.read_text().replace("Do patch.", "Refresh the synthetic patch."))
                    self.start("patch", name)
                    reset(source)
                    cli("land", "patch", source, code=core.EXIT_BEHIND)
                    reset(target)
                    cli("check", "patch")
                    spec_reset = expect_action("review", target)
                    print(f"accepted spec change then behind and check: {spec_reset}")

    def test_restart_land_requires_fresh_review(self):
        for name in ("cleanup-revoked", "cleanup-pre-fix-state", "cleanup-identical", "legacy"):
            def cli(*argv, code=0):
                actual, out = self.run_cli(argv[0], name, *argv[1:])
                self.assertEqual(actual, code, out)
                return out if argv[0] != "land" else actual

            def expect_action(expected, sha):
                action = json.loads(cli("next", "--json"))[0]
                self.assertEqual((action["phase"], action["action"], action["sha"]),
                                 ("patch", expected, sha))
                return action["action"]

            with self.subTest(scenario=name):
                folder = self.write_nebula([phase("patch"), phase("advance")], name)
                info = self.start("patch", name)
                if name != "legacy":
                    cli("clean", "--all")
                    info = self.start("patch", name)
                    boundary = ledger.read_ledger(folder)[-1]
                    self.assertTrue(boundary["restart_after_cleanup"])
                wt = info["worktree"]
                approved = self.commit_in(wt, "patch.txt")
                cli("check", "patch")
                cli("review", "patch", approved, "pass")
                tip = approved
                if name != "cleanup-identical":
                    tip = self.commit_in(wt, "changed.txt")
                    cli("check", "patch")
                    self.assertEqual(cli("land", "patch", tip, code=core.EXIT_REVIEW),
                                     core.EXIT_REVIEW)
                    self.assertEqual(ledger.read_ledger(folder)[-1]["outcome"], "needs-review")
                    if name == "legacy":
                        self.assertEqual(self.phase_state(folder, "patch")["approved_sha"], approved)
                    else:
                        self.assertNotIn("approved_sha", self.phase_state(folder, "patch"))
                advance = self.pass_phase("advance", "advance.txt", name=name)
                behind = cli("land", "patch", tip, code=core.EXIT_BEHIND)
                integration = info["nebula_branch"]
                subprocess.run(["git", "reset", "--hard", approved], cwd=wt,
                               check=True, capture_output=True)
                subprocess.run(["git", "rebase", integration], cwd=wt,
                               check=True, capture_output=True)
                rebased = gitops.git("rev-parse", "HEAD", cwd=wt)
                self.assertNotEqual(approved, rebased)
                neb = nebula_store.Nebula(name)
                self.assertEqual(proof_runs.phase_changes(neb, approved), proof_runs.phase_changes(neb, rebased))
                if tip != approved:
                    self.assertNotEqual(proof_runs.phase_changes(neb, tip), proof_runs.phase_changes(neb, rebased))
                cli("check", "patch")

                if name == "cleanup-pre-fix-state":
                    # Older land recorded the refusal in the ledger alone.
                    state_file = folder / "state.json"
                    state = json.loads(state_file.read_text())
                    state["phases"]["patch"]["approved_sha"] = approved
                    state_file.write_text(json.dumps(state))

                if name in ("cleanup-revoked", "cleanup-pre-fix-state"):
                    before = expect_action("review", rebased)
                    refused = cli("land", "patch", rebased, code=core.EXIT_REVIEW)
                    ph = self.phase_state(folder, "patch")
                    self.assertEqual(ph["status"], "running")
                    self.assertNotIn("approved_sha", ph)
                    self.assertEqual(gitops.git("rev-parse", integration, cwd=wt), advance)
                    cli("review", "patch", rebased, "pass")
                    cli("check", "patch")
                    after = expect_action("land", rebased)
                    landed = cli("land", "patch", rebased)
                    print(f"{name}, equivalent patch: behind exit={behind}, next={before}, "
                          f"land exit={refused}, phase running and integration intact. "
                          f"Fresh pass: next={after}, land exit={landed}.")
                else:
                    action = expect_action("land", rebased)
                    landed = cli("land", "patch", rebased)
                    print(f"{name}, equivalent patch: behind exit={behind}, "
                          f"next={action}, land exit={landed}.")
                self.assertEqual(self.phase_state(folder, "patch")["status"], "passed")
                self.assertEqual(gitops.git("rev-parse", integration, cwd=wt), rebased)

    def test_next_command_cli_follows_a_run(self):
        d = self.write_nebula([phase("a"), phase("b", deps=["a"])])
        code, out = self.run_cli("next", "demo")
        self.assertEqual((code, out), (0, "start a: quasar start demo a\n"))
        info = self.start("a")
        code, out = self.run_cli("next", "demo")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("wait a: "), out)
        head = self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        code, out = self.run_cli("next", "demo", "--json")
        actions = json.loads(out)
        self.assertEqual([(a["action"], a["sha"]) for a in actions], [("review", head), ("blocked", None)])
        self.assertEqual(actions[0]["command"], f"quasar review demo a {head} pass|fail --report <file>")
        state = json.loads((d / "state.json").read_text())
        state["phases"]["a"]["status"] = "spec-defect"
        (d / "state.json").write_text(json.dumps(state))
        code, out = self.run_cli("next", "demo")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(f"check-state a {head[:10]}: "), out)
        self.assertIn("follow the run skill", out)

    def test_next_command_phase_specs_reads_the_spec(self):
        self.write_nebula([phase("a"), phase("b", deps=["a"], lands="false")])
        self.assertEqual(scheduler.phase_specs(nebula_store.Nebula("demo")),
                         [{"id": "a", "depends_on": [], "lands": True},
                          {"id": "b", "depends_on": ["a"], "lands": False}])

    def test_cleanups_next_command_loads_the_spec_once(self):
        self.write_nebula([phase("a"), phase("b", deps=["a"])])
        with mock.patch.object(nebula_store.Nebula, "load_spec", autospec=True,
                               side_effect=nebula_store.Nebula.load_spec) as load_spec:
            code, out = self.run_cli("next", "demo")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("start a: "), out)
        self.assertEqual(load_spec.call_count, 1)

    def test_next_command_invalid_spec_exits_1(self):
        d = self.write_nebula([phase("a", deps=["missing"])])
        code, out = self.run_cli("next", "demo")
        self.assertEqual(code, 1)
        self.assertIn("error: nebula is invalid", out)
        self.assertIn("unknown phase 'missing'", out)
        with self.assertRaises(core.QuasarError):
            scheduler.phase_specs(nebula_store.Nebula("demo"))
        self.assertFalse((d / "state.json").exists())

    def test_next_command_writes_nothing(self):
        d = self.write_nebula([phase("a"), phase("b", deps=["a"])])
        info = self.start("a")
        self.commit_in(info["worktree"], "a.txt")
        self.assertEqual(self.run_cli("check", "demo", "a")[0], 0)
        before = self.snapshot(d)
        for argv in (["next", "demo"], ["next", "demo", "--json"]):
            self.assertEqual(self.run_cli(*argv)[0], 0)
        self.assertEqual(self.snapshot(d), before)


ROOT = Path(__file__).resolve().parent.parent
RUN_SKILL = "skills/run/SKILL.md"


def flat(rel: str) -> str:
    """The file's text with every run of whitespace made one space."""
    return " ".join((ROOT / rel).read_text().split())


def skill_section(text: str, number: str) -> str:
    """The flattened text of `## <number>. ...` up to the next `## ` heading."""
    start = text.index(f"## {number}. ")
    end = text.find(" ## ", start + 1)
    return text[start:end if end != -1 else None]


class RunSkillNextTests(Fixture):
    """The run skill takes the next action from `quasar next` instead of its own prose."""

    skill = flat(RUN_SKILL)

    def test_workflow_qualifies_same_name_tag_refs(self):
        def cli(*args, code=0):
            actual, output = self.run_cli(*args)
            self.assertEqual(actual, code, output)
            return output

        def git(*args, cwd=None, code=0):
            result = subprocess.run(["git", *args], cwd=cwd or self.repo, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, code, result.stderr)
            return result.stdout.strip()

        def documented(text, prefix, **values):
            commands = [command.removeprefix("cd <worktree> && ")
                        for command in re.findall(r"`([^`]+)`", text)]
            commands = [command for command in commands if command.startswith(prefix)]
            self.assertEqual(len(commands), 1, prefix)
            command = commands[0]
            for key, value in values.items():
                command = command.replace(f"<{key}>", value)
            return command.split()[1:]

        folder = self.write_nebula([phase("patch"), phase("advance"), phase("trial", lands=False)])
        started = self.start("patch")
        wt = started["worktree"]
        nebula_branch = started["nebula_branch"]
        base_sha = git("rev-parse", "HEAD")
        original = self.commit_in(wt, "patch.txt")
        trial_sha = self.pass_phase("trial", "trial.txt")
        trial_branch = self.phase_state(folder, "trial")["branch"]
        for name in (nebula_branch, trial_branch):
            git("tag", name, base_sha)
        tags = git("for-each-ref", "refs/tags")
        advanced = self.pass_phase("advance", "advance.txt", note="Synthetic branch advance")
        self.assertEqual(git("rev-parse", f"refs/heads/{nebula_branch}"), advanced)

        behind = cli("land", "demo", "patch", original, code=core.EXIT_BEHIND)
        action, = [action for action in json.loads(cli("next", "demo", "--json"))
                   if action["action"] == "rebase"]
        recovery = json.loads(cli("status", "demo", "--handoff", "patch"))
        self.assertEqual(recovery["start"], started)
        self.assertFalse(recovery["rebase_in_progress"])
        self.assertIn("`git rebase --continue`", action["say"])
        run = skill_section(self.skill, "2")
        rebase_instructions = (
            ("CLI land guidance", behind),
            ("scheduler live and replacement coder guidance", action["say"]),
            ("run skill rebase instructions", run),
            ("coder prompt", flat("agents/coder.md")),
        )
        for label, instructions in rebase_instructions:
            with self.subTest(instructions=label):
                git("reset", "--hard", original, cwd=wt)
                cmd = documented(instructions, "git rebase refs/", nebula_branch=nebula_branch)
                git(*cmd, cwd=wt)
                git("merge-base", "--is-ancestor", advanced, "HEAD", cwd=wt)
                self.assertEqual(git("rev-parse", "HEAD^", cwd=wt), advanced)
                print(f"{label}: git {' '.join(cmd)} rebased onto the advanced integration tip")

        reviewer = flat("agents/reviewer.md")
        phase_review, nebula_review = reviewer.split("## Nebula mode", 1)
        for label, instructions in (
            ("Replacement coder", skill_section(self.skill, "1")),
            ("Phase reviewer", phase_review),
        ):
            diff = documented(instructions, "git diff ", nebula_branch=nebula_branch)
            log = documented(instructions, "git log ", nebula_branch=nebula_branch)
            self.assertEqual(git(*diff, "--name-only", cwd=wt), "patch.txt")
            self.assertEqual(git(*log, cwd=wt), git("log", "-1", "--oneline", cwd=wt))
            print(f"{label}: git {' '.join(diff)} and git {' '.join(log)} select only the phase change")

        diff = documented(nebula_review, "git diff ", nebula_branch=nebula_branch, base_sha=base_sha)
        show = documented(nebula_review, "git show refs/heads/<nebula_branch>",
                          nebula_branch=nebula_branch, path="advance.txt")
        self.assertEqual(git(*diff, "--name-only"), "advance.txt")
        self.assertEqual(git(*show), "x")
        print(f"Nebula reviewer: git {' '.join(diff)} and git {' '.join(show)} select the advanced source")

        show_trial = documented(nebula_review, "git show refs/heads/<branch>", branch=trial_branch)
        self.assertEqual(git(*show_trial, "--format=%H", "--no-patch"), trial_sha)
        self.assertIn("+++ b/trial.txt", git(*show_trial))
        cli("clean", "demo", "--all")
        git("show-ref", "--verify", "--quiet", f"refs/heads/{trial_branch}", code=1)
        show_commit = documented(nebula_review, "git show <commit>", commit=trial_sha)
        self.assertEqual(git(*show_commit, "--format=%H", "--no-patch"), trial_sha)
        self.assertIn("+++ b/trial.txt", git(*show_commit))
        self.assertEqual(git("for-each-ref", "refs/tags"), tags)
        print(f"Nebula reviewer: git {' '.join(show_trial)} selects the recorded throwaway branch")
        print("After cleanup, the recorded SHA still selects the same throwaway source. Tags are unchanged.")

    def test_run_skill_next_names_quasar_next(self):
        self.assertIn("## 2. Follow `quasar next`", self.skill,
                      f"{RUN_SKILL}: section 2 must be the loop that follows `quasar next`")
        self.assertIn("Run `quasar next <name>` now (and on resume)", self.skill)
        self.assertIn("When `quasar next` prints `final-review`", skill_section(self.skill, "5"),
                      f"{RUN_SKILL}: the final review starts on `quasar next`'s `final-review`")

    def test_run_skill_next_runs_after_recorded_events(self):
        loop = skill_section(self.skill, "2")
        self.assertIn("after any `land`, `review`, `set` or `start`, run `quasar next`", loop,
                      f"{RUN_SKILL}: run `quasar next` again after every command that records")
        self.assertIn("after handling each coder report", loop)
        self.assertIn("Handle each as it arrives, then run `quasar next`",
                      skill_section(self.skill, "3"))

    def test_run_skill_next_covers_every_action_kind(self):
        loop = skill_section(self.skill, "2")
        for kind in set(scheduler.ACTIONS) - {"done", "blocked"}:
            self.assertIn(f"**`{kind}`**", loop,
                          f"{RUN_SKILL}: section 2 must say what the `{kind}` action needs")

    def test_run_skill_repeat_fail_checks_the_spec_then_replaces_the_coder(self):
        loop = skill_section(self.skill, "2")
        bullet = loop[loop.index("**`repeat-fail`**"):loop.index("**`rebase`**")]
        for rule in ("Read both failing reviews and the spec as the planner",
                     "ambiguous, wrong or impossible", "(section 4)", "spec-defect",
                     "findings of both reviews", "replacement coder with fresh context",
                     '"Recover a replacement coder"', "quasar agent <name> <phase> coder <agent-id>",
                     "send nothing to the previous coder",
                     "treat the replacement as the phase's only coder", "16384 characters",
                     "only the findings for the shared failed `D<n>` items",
                     "name the two review files for the rest"):
            self.assertIn(rule, bullet)
        fix = loop[loop.index("**`fix`**"):loop.index("**`repeat-fail`**")]
        self.assertIn("`## Constraints` section", fix)
        self.assertIn("When `nebula.md` has no `## Constraints` section, send the findings and that line.", fix)
        recover = loop[loop.index("### Recover a replacement coder"):]
        self.assertIn("`## Constraints` section, verbatim", recover)

    def test_run_skill_next_keeps_note_and_friction_on_land(self):
        self.assertIn('quasar land <name> <phase> <sha> --note "<the coder\'s Handoff text>" '
                      '--friction "<the coder\'s Friction text>"', self.skill)
        self.assertIn("Pass both on every `land` call", self.skill)

    def test_run_skill_does_not_run_the_fast_judge(self):
        # The fast judge is off for runs (2026-12-06); its commands stay for experiments.
        for command in ("quasar judge ", "quasar judge-setup", "quasar judge-stop"):
            self.assertNotIn(command, self.skill)

    def test_run_skill_next_restates_no_exit_codes(self):
        for token in ("exit 3", "exit 4", "exit 5"):
            self.assertNotIn(token, self.skill.lower(), (
                f"{RUN_SKILL}: {token!r} restates a decision `quasar next` makes; tell the "
                "scheduler to run `quasar next` instead"))

    def test_run_skill_next_readme_says_the_run_follows_it(self):
        readme = flat("README.md")
        self.assertNotIn("doesn't use it yet", readme)
        self.assertIn("The run skill runs it at the start of a run and after every recorded "
                      "event", readme)
        how = readme[readme.index("## How a run works"):]
        self.assertIn("1. The scheduler follows `quasar.py next`", how)


if __name__ == "__main__":
    unittest.main()
