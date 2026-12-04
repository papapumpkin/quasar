"""Tests for scripts/scheduler.py and `quasar.py next`. Run: python3 -m unittest discover tests"""

import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_quasar import Fixture, phase  # noqa: E402

import quasar  # noqa: E402
import scheduler  # noqa: E402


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
        for i in range(quasar.REVIEW_CAP):
            events += [check("p", sha(10 + i)), review("p", sha(10 + i), "fail")]
            want = "review-cap" if i + 1 >= quasar.REVIEW_CAP else "fix"
            self.assertEqual(self.one(events)["action"], want, i)
        self.assertIn(f"{quasar.REVIEW_CAP} reviews", self.one(events)["say"])

    def test_next_command_review_cap_resets_after_new_spec_hash(self):
        fails = [e for i in range(quasar.REVIEW_CAP - 1)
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
        self.assertEqual((final["action"], final["phase"], final["command"]), ("final-review", "-", None))
        self.assertIn("final review was started", final["say"])
        self.assertIn("sections 5 to 7", final["say"])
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
            "review": ([start(pid), check(pid, A)],
                       f"quasar review neb p {A} pass|fail --report <file>", "new reviewer agent with fresh context"),
            "land": ([start(pid), check(pid, A), review(pid, A, "pass")],
                     f'quasar land neb p {A} --note "<the coder\'s Handoff text>" '
                     '--friction "<the coder\'s Friction text>"', None),
            "fix": ([start(pid), check(pid, A), review(pid, A, "fail")], None,
                    "blocking findings in reviews/p.md to the same coder"),
            "review-cap": ([start(pid)] + [review(pid, A, "fail")] * quasar.REVIEW_CAP, None,
                           "spec-defect"),
            "rebase": ([start(pid), check(pid, A), review(pid, A, "pass"), land(pid, A, "behind")],
                       None, "rebase onto quasar/neb"),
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
        seen |= {"blocked", "check-state", "final-review", "final-review-started"}
        self.assertEqual(seen, set(scheduler.ACTIONS))
        for kind in scheduler.ACTIONS:
            filled = scheduler.action(kind, pid, A, name, deps="a", fails=5, derived="running",
                                      status="passed")
            for value in (filled["command"], filled["say"]):
                self.assertNotIn(str(Path.home()), value or "")
                self.assertFalse((value or "").startswith("/"))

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
                              + (" (started)" if a["phase"] == "-" and not a["command"] else "")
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
        self.assertIn("final review was started", final["say"])


class NextCommandCliTests(Fixture):
    def snapshot(self, d):
        return {str(p.relative_to(d)): (p.read_bytes(), p.stat().st_mtime_ns)
                if p.is_file() else (None, None) for p in sorted(d.rglob("*"))}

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
        self.assertEqual(scheduler.phase_specs(quasar.Nebula("demo")),
                         [{"id": "a", "depends_on": [], "lands": True},
                          {"id": "b", "depends_on": ["a"], "lands": False}])

    def test_cleanups_next_command_loads_the_spec_once(self):
        self.write_nebula([phase("a"), phase("b", deps=["a"])])
        with mock.patch.object(quasar.Nebula, "load_spec", autospec=True,
                               side_effect=quasar.Nebula.load_spec) as load_spec:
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
        with self.assertRaises(quasar.QuasarError):
            scheduler.phase_specs(quasar.Nebula("demo"))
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


class RunSkillNextTests(unittest.TestCase):
    """The run skill takes the next action from `quasar next` instead of its own prose."""

    skill = flat(RUN_SKILL)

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
        for kind in set(scheduler.ACTIONS) - {"done", "blocked", "final-review-started"}:
            self.assertIn(f"**`{kind}`**", loop,
                          f"{RUN_SKILL}: section 2 must say what the `{kind}` action needs")

    def test_run_skill_next_keeps_note_and_friction_on_land(self):
        self.assertIn('quasar land <name> <phase> <sha> --note "<the coder\'s Handoff text>" '
                      '--friction "<the coder\'s Friction text>"', self.skill)
        self.assertIn("Pass both on every `land` call", self.skill)

    def test_run_skill_next_keeps_the_shadow_judge_rule(self):
        self.assertIn("quasar judge <name> <phase> <sha> --notes <scratch>/<phase>-notes.md "
                      "> /dev/null 2>&1 || true", self.skill)
        self.assertIn("nothing about the judge, its output or its records is ever given to any "
                      "agent or used for any decision", self.skill)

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
