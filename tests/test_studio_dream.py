"""Tests for what Studio shows of past nebulas' lessons and repeated findings, for drafts of
experiments, and for their routes. The screens are in test_studio_dream_web.py.

Run: python3 tests/run.py test_studio_dream"""

import concurrent.futures
import itertools
import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_lessons  # noqa: E402
import studio_world  # noqa: E402
import test_studio_evidence  # noqa: E402
import test_studio_plan  # noqa: E402
import test_studio_server  # noqa: E402
from quasar_core import dream_signals  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import dream  # noqa: E402
from quasar_core.studio import revisions  # noqa: E402
from quasar_core.studio import store  # noqa: E402

LEASE = "Test that an expired lease is refused."
why, review, start = studio_lessons.why, studio_lessons.review, studio_lessons.start


class DreamCase:
    """What the tests of Dream share, for a ServerCase: three nebulas whose reviews failed."""

    def setUp(self):
        super().setUp()
        self.retry = self.make("worker-retry", {"lease": "passed"})
        start(self.retry, "lease")
        review(self.retry, "lease", 1, "D1 an expired lease is accepted. Catch: a test with a past expiry")
        review(self.retry, "lease", 2, "D1 a lease from yesterday still counts Catch: a clock in the test")
        self.handoff = self.make("job-handoff", {"queue": "passed"})
        start(self.handoff, "queue")
        review(self.handoff, "queue", 1, "D2 the lease isn't renewed", blocking=("queue.py:3 swallows errors Catch: a lint rule",))
        review(self.handoff, "queue", 2, verdict="pass")

    def make(self, name, phases, repo=None):
        return studio_world.nebula(repo or self.repo, name, f"The plan of {name}", phases)

    def lessons(self, *entries, watching=(), ideas=(), repo=None):
        text = "".join(f"## {title}\n{''.join(those)}\n" for title, those in
                       (("Lessons", entries), ("Watching", watching), ("Ideas", ideas)))
        return studio_lessons.write_lessons(repo or self.repo, text)

    def lease_lesson(self, *references):
        return self.lessons(f"- [L1] {LEASE} (seen: worker-retry, job-handoff)\n" + (why(*references) if references else ""))

    def dream(self):
        return self.get_json(f"/api/dream?project={self.project}")

    def found(self, id):
        return next(f for f in self.dream()["findings"] if f["id"] == id)

    def opened(self, id):
        return self.get_json(f"/api/dream/{self.project}/{id}")

    def reviews(self):
        return [f for f in self.dream()["findings"] if f["source"] == "review"]

    def draft(self, request="q-1", status=200, **fields):
        got, _, data = self.ask("POST", "/api/drafts", {"request_id": request, "project": self.project, "finding": "L1",
                                                        "text": "Try it.", **fields})
        self.assertEqual(got, status, data)
        return json.loads(data)

    def drafts(self):
        return self.get_json(f"/api/drafts?project={self.project}")


class FindingsTests(DreamCase, test_studio_server.ServerCase):
    def sources(self, found, link):
        return [(s["nebula"], s["phase"], s["kind"], s["round"]) for s in found["sources"] if s["link"] == link]

    def test_d1_an_exact_source_is_that_very_report_and_a_candidate_is_marked(self):
        studio_lessons.defect(self.handoff, "queue", 1, "Criterion: D3\nWhy: it contradicts D2")
        self.lease_lesson("worker-retry lease round 2", "job-handoff queue defect 1", "job-handoff queue friction", "worker-retry comment c1")
        got = self.found("L1")
        self.assertEqual(self.sources(got, "exact"), [("worker-retry", "lease", "round", 2), ("job-handoff", "queue", "defect", 1)])
        self.assertEqual(self.sources(got, "candidate"), [("worker-retry", "lease", "round", 1), ("job-handoff", "queue", "round", 1)])
        self.assertEqual(got["references"], ["job-handoff queue friction", "worker-retry comment c1"])
        self.assertEqual((got["source"], got["title"], got["seen_in"], got["catch"]), ("lesson", LEASE, ["worker-retry", "job-handoff"], None))
        self.assertEqual((got["occurrences"], got["round_count"]), (2, 1))   # candidates and defects are no reviews counted
        exact = {s["kind"]: s for s in got["sources"] if s["link"] == "exact"}
        self.assertEqual((exact["round"]["verdict"], exact["defect"]["verdict"]), ("fail", None))
        self.assertIn("a lease from yesterday still counts", exact["round"]["excerpt"])
        self.assertEqual(exact["defect"]["excerpt"], "Criterion: D3 Why: it contradicts D2")
        self.assertTrue(all(s["available"] for s in got["sources"]))
        self.assertEqual(set(got), {"id", "source", "title", "seen_in", "occurrences", "round_count", "sources", "references", "catch"})
        self.assertEqual(set(got["sources"][0]), {"link", "kind", "nebula", "phase", "round", "verdict", "excerpt", "available"})

    def test_d1_projects_with_the_same_names_keep_apart(self):
        other = self.repo.parent / "other"
        shutil.copytree(self.repo, other, symlinks=True)
        second = config.add_project(other)["id"]
        twin = self.make("worker-retry", {"lease": "passed"}, other)
        start(twin, "lease")
        review(twin, "lease", 1, "D1 the other project's trouble")
        self.lease_lesson("worker-retry lease round 1")
        self.lessons("- [L1] Another. (seen: worker-retry, x)\n" + why("worker-retry lease round 1"), repo=other)
        self.assertIn("an expired lease", self.found("L1")["sources"][0]["excerpt"])
        self.assertIn("the other project's trouble", self.get_json(f"/api/dream/{second}/L1")["sources"][0]["excerpt"])

    def test_d1_a_reference_given_twice_counts_once(self):
        self.lease_lesson("worker-retry lease round 1", "worker-retry lease round 001")
        self.assertEqual((self.found("L1")["round_count"], len(self.sources(self.found("L1"), "exact"))), (1, 1))

    def test_d2_two_rounds_failing_one_criterion_are_one_occurrence(self):
        (got,) = self.reviews()
        self.assertEqual((got["occurrences"], got["round_count"], got["seen_in"]), (1, 2, ["worker-retry"]))
        self.assertRegex(got["id"], r"^r-[0-9a-f]{12}$")
        self.assertEqual((got["title"], got["catch"]), ("a lease from yesterday still counts", "a clock in the test"))
        self.assertEqual(self.sources(got, "exact"), [("worker-retry", "lease", "round", 1), ("worker-retry", "lease", "round", 2)])
        self.assertIn("a past expiry", got["sources"][0]["excerpt"])

    def test_d2_a_number_means_another_criterion_after_the_spec_changed(self):
        neb = self.make("changed", {"a": "passed"})
        start(neb, "a", "1")
        review(neb, "a", 1, "D1 one thing")
        start(neb, "a", "2")
        review(neb, "a", 2, "D1 another thing")
        self.assertEqual([f["seen_in"] for f in self.reviews()], [["worker-retry"]])
        review(neb, "a", 3, "D1 worded anew")
        self.assertEqual([f["seen_in"] for f in self.reviews()], [["changed"], ["worker-retry"]])
        self.assertEqual([s["round"] for s in self.reviews()[0]["sources"]], [2, 3])

    def test_d2_an_unknown_spec_joins_numbers_only_by_their_text(self):
        neb = self.make("older", {"a": "passed"})
        (neb.dir / "ledger.jsonl").write_text("")
        start(neb, "a", None)
        review(neb, "a", 1, "D1 one thing")
        review(neb, "a", 2, "D1 another thing")
        self.assertEqual(len(self.reviews()), 1)
        review(neb, "a", 3, "D1  One thing Catch: a test")
        self.assertEqual([s["round"] for s in self.reviews()[0]["sources"]], [1, 3])

    def test_d2_other_items_are_the_same_only_by_their_text(self):
        neb = self.make("texts", {"a": "passed", "b": "passed"})
        for phase in ("a", "b"):
            start(neb, phase)
        review(neb, "a", 1, "Contracts: the name is wrong Catch: a grep", blocking=("a.py:3 leaks a file. Catch: a test",), proof="FAIL: nothing shown")
        start(neb, "a", "2")
        review(neb, "a", 2, "Contracts: the name is still wrong", blocking=("A.py:3   leaks a\n  file.",), proof="FAIL: nothing shown")
        review(neb, "b", 1, "Contracts: the name is wrong")   # another phase
        review(neb, "b", 2, blocking=("a.py:3 leaks a file.",))
        mine = [f for f in self.reviews() if f["seen_in"] == ["texts"]]
        self.assertEqual([(f["title"], f["round_count"], f["catch"]) for f in mine], [("A.py:3 leaks a file.", 2, None)])

    def test_d2_the_last_capital_catch_after_white_space_starts_that_part(self):
        neb = self.make("words", {"a": "passed"})
        start(neb, "a")
        for text, title, catch in (
                ("it fails. Catch: a test", "it fails.", "a test"), ("it fails (twice.) Catch: a\n  test", "it fails (twice.)", "a test"),
                ("a `Catch:` in the middle", "a `Catch:` in the middle", None), ("it fails Catch: a test", "it fails", "a test"),
                ("try/catch: x", "try/catch: x", None), ("try/Catch: x", "try/Catch: x", None),
                ("it fails. catch: this", "it fails. catch: this", None), ("it fails.Catch: this", "it fails.Catch: this", None),
                ("no Catch: here. Catch: a test. Then more", "no Catch: here.", "a test. Then more"), ("it says Catch: twice Catch: a test", "it says Catch: twice", "a test")):
            with self.subTest(text=text):
                number = 1 + len(list((neb.dir / "reviews" / "a").glob("*.md")))
                review(neb, "a", number, f"D{number} {text}")
                review(neb, "a", number + 1, f"D{number} {text}")
                (got,) = [f for f in self.reviews() if f["seen_in"] == ["words"] and f["sources"][0]["round"] == number]
                self.assertEqual((got["title"], got["catch"]), (title, catch))

    def test_d2_that_part_may_open_the_text(self):
        self.assertEqual(dream._split("Catch: a test"), ("", "a test"))

    def test_d2_a_lesson_that_names_the_rounds_stands_for_the_finding(self):
        (before,) = self.reviews()
        self.lease_lesson("worker-retry lease round 1", "job-handoff queue round 1")
        self.assertEqual([f["id"] for f in self.reviews()], [before["id"]])
        self.lease_lesson("worker-retry lease round 1", "worker-retry lease round 2")
        self.assertEqual(self.reviews(), [])

    def test_d2_the_order_and_at_most_fifty_reviews(self):
        self.lessons("- [L2] Second. (seen: worker-retry, job-handoff)\n", "- [L1] First. (seen: worker-retry, job-handoff)\n",
                     watching=["- [W1] Watch. (seen: job-handoff)\n"], ideas=["- [I1] Guess | compare: a and b (seen: job-handoff)\n"])
        neb = self.make("many", {"a": "passed"})
        for number in (1, 2, 3):
            review(neb, "a", number, *(f"Thing {n} is wrong" for n in range(51 if number < 3 else 1)))
        got = self.dream()
        self.assertEqual([f["id"] for f in got["findings"][:4]], ["L2", "L1", "W1", "I1"])
        self.assertEqual([f["source"] for f in got["findings"][2:5]], ["watching", "idea", "review"])
        self.assertEqual([f["round_count"] for f in got["findings"][4:]], [3] + [2] * 49)
        self.assertEqual((got["findings"][4]["title"], len(got["findings"])), ("Thing 0 is wrong", 54))
        self.assertIn("2 more findings of reviews aren't listed.", got["messages"])

    def test_d3_no_lessons_file_and_no_reviews(self):
        self.assertIn("no lessons file yet", self.dream()["messages"][0])
        for neb in (self.retry, self.handoff):
            shutil.rmtree(neb.dir / "reviews")
        got = self.dream()
        self.assertEqual(got["findings"], [])
        self.assertIn("No review of this project's nebulas can be read yet.", got["messages"])

    def test_d3_format_errors_are_said_and_the_rest_is_listed(self):
        self.lessons(f"- [L1] {LEASE} (seen: worker-retry, job-handoff)\n", "- [L1] The same ID. (seen: worker-retry, job-handoff)\n",
                     "- [X9] A strange ID. (seen: worker-retry, job-handoff)\n", "- no ID at all\n", "- [L4] Unseen.\n")
        got = self.dream()
        self.assertEqual([f["id"] for f in got["findings"] if f["source"] == "lesson"], ["L1", "L4"])
        self.assertEqual(self.found("L1")["title"], LEASE)
        said = "\n".join(got["messages"])
        for words in ("line 3, L1: duplicate id", "The same ID.", "line 4, X9: id 'X9'", "A strange ID.", "line 5: malformed entry", "line 6, L4: no seen list"):
            self.assertIn(words, said)

    def test_d3_a_lessons_file_that_cannot_be_read(self):
        path = self.lease_lesson()
        path.write_bytes(b"\xff\xfe## Lessons")
        self.assertIn("The lessons file isn't readable text.", self.dream()["messages"])
        kept = path.with_name("elsewhere.md")
        path.rename(kept)
        path.symlink_to(kept)
        self.assertIn("symlink", self.dream()["messages"][0])
        self.assertEqual(len(self.reviews()), 1)

    def test_d3_a_nebula_that_is_gone(self):
        self.lease_lesson("worker-retry lease round 1", "job-handoff queue round 1")
        shutil.rmtree(self.retry.dir)
        self.assertIn("L1 was seen in worker-retry, which this project has no folder of any more.", self.dream()["messages"])
        got = self.opened("L1")
        self.assertEqual([(s["available"], s["verdict"], s["excerpt"] != "") for s in got["sources"]], [(False, None, False), (True, "fail", True)])
        self.assertIn("no folder of this nebula", got["outcomes"][0]["reason"])

    def test_d3_a_deleted_or_damaged_round(self):
        (self.retry.dir / "reviews" / "lease" / "002.md").unlink()
        self.lease_lesson("worker-retry lease round 2")
        got = self.found("L1")
        self.assertEqual((got["sources"][0]["available"], got["sources"][0]["verdict"], got["sources"][0]["excerpt"]), (False, "fail", ""))
        self.assertEqual(self.reviews(), [])   # one readable round repeats nothing
        (self.retry.dir / "reviews" / "lease" / "001.md").write_text("Nothing of use\n- [FAIL] D1 no")
        self.assertEqual(self.sources(self.found("L1"), "candidate"), [("job-handoff", "queue", "round", 1)])

    def test_d3_a_history_that_cannot_be_read_hides_no_other(self):
        (self.handoff.dir / "ledger.jsonl").unlink()
        (self.handoff.dir / "ledger.jsonl").symlink_to(self.retry.dir / "ledger.jsonl")
        self.assertEqual(len([m for m in self.dream()["messages"] if m.startswith("job-handoff: ")]), 1)
        self.assertEqual(len(self.reviews()), 1)

    def test_d3_only_names_are_opened(self):
        secret = self.repo.parent / "secret"
        shutil.copytree(self.retry.dir, secret)
        (self.retry.dir.parent / "linked").symlink_to(secret)
        depth = os.path.relpath(secret, self.retry.dir.parent)
        self.lease_lesson(f"{depth} lease round 1", "worker-retry ../lease round 1", "linked lease round 1", "worker-retry lease round 0",
                          "worker-retry lease round 1000", "Worker-Retry lease defect 1")
        with mock.patch.object(dream.records, "place", wraps=dream.records.place) as place:
            got = self.opened("L1")
        exact = [s for s in got["sources"] if s["link"] == "exact"]
        self.assertEqual([s["available"] for s in exact], [False] * 6)
        self.assertEqual({s["excerpt"] for s in exact}, {""})
        self.assertTrue(all(o["reason"] for o in got["outcomes"]))
        self.assertFalse([c for c in place.call_args_list if ".." in str(c)])
        shutil.rmtree(self.handoff.dir / "reviews")
        (self.handoff.dir / "reviews").symlink_to(secret / "reviews")
        self.assertNotIn("job-handoff", [s["nebula"] for s in self.found("L1")["sources"]])

    def test_d3_an_unknown_finding_and_project(self):
        for path in (f"/api/dream/{self.project}/L77", f"/api/dream/{self.project}/r-000000000000", "/api/dream/nowhere/L1",
                     "/api/dream?project=nowhere", "/api/dream", "/api/drafts?project=nowhere", "/api/drafts"):
            with self.subTest(path=path):
                self.assertRefused(self.ask("GET", path), 404, "not-found")
        self.assertIn(b"no longer exists", self.ask("GET", f"/api/dream/{self.project}/L77")[2])

    def test_d4_only_reports_and_lessons_are_quoted_and_briefly(self):
        spec = self.retry.dir / "nebula.md"
        spec.write_text(spec.read_text().replace("## Goal", "## Request\n> (2026-12-01, the user) MARKER-REQUEST\n\n## Goal"))
        for name in ("transcript.jsonl", "reviews/lease/transcript.jsonl", "comments.json"):
            (self.retry.dir / name).write_text(json.dumps({"text": "MARKER-TRANSCRIPT"}))
        studio_lessons.log(self.retry, {"event": "agent", "phase": "lease", "transcript": "MARKER-PATH"})
        review(self.retry, "lease", 3, "D1 " + "very long " * 200 + "Catch: " + "a test " * 200)
        studio_lessons.defect(self.retry, "lease", 1, "Why: " + "word " * 500)
        self.lease_lesson("worker-retry lease round 1", "worker-retry lease defect 1")
        self.draft()
        (repeated,) = self.reviews()
        answers = [self.dream(), self.opened("L1"), self.opened(repeated["id"]), self.drafts()]
        self.assertNotIn("MARKER", json.dumps(answers))
        for found in answers[0]["findings"]:
            texts = [s["excerpt"] for s in found["sources"]] + [found["catch"] or ""]
            self.assertLessEqual(max(map(len, texts)), 300)
        self.assertLessEqual(len(repeated["title"]), 300)


class OutcomeTests(DreamCase, test_studio_server.ServerCase):
    def land(self):
        self.landed = studio_lessons.land(self.retry, "lease", "lease.txt")
        self.queue = studio_lessons.land(self.handoff, "queue", "queue.txt")
        self.lease_lesson("worker-retry lease round 1", "worker-retry lease round 2")

    def outcome(self):
        (got,) = self.opened("L1")["outcomes"]
        self.assertEqual(set(got), {"nebula", "phase", "commit", "merged", "reverts", "follow_ups", "reason"})
        self.assertEqual(got["merged"] is None, bool(got["reason"]))   # unknown exactly when it says why
        return got

    def fake_git(self, script):
        """A `git` earlier on the PATH, for a `with` statement; "$REAL" is the real one."""
        folder = self.repo.parent / "fake-git"
        folder.mkdir(exist_ok=True)
        (folder / "git").write_text(f"#!/bin/sh\nREAL='{shutil.which('git')}'\n{script}\n")
        (folder / "git").chmod(0o755)
        return mock.patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"})

    def test_d2_a_revert_and_a_later_change_are_two_things(self):
        self.land()
        got = self.outcome()   # of the exact sources only, though job-handoff has landed too
        self.assertEqual((got["nebula"], got["phase"], got["commit"], got["merged"], got["reverts"], got["follow_ups"], got["reason"]),
                         ("worker-retry", "lease", self.landed, True, [], [], None))
        studio_lessons.commit(self.repo, "lease.txt", "changed\n", "Tidy the lease")
        got = self.outcome()
        self.assertEqual(([c["subject"] for c in got["follow_ups"]], got["reverts"]), (["Tidy the lease"], []))
        studio_lessons.git(self.repo, "commit", "-q", "--allow-empty", "-m", f'Revert "Add lease.txt"\n\nThis reverts commit {self.landed}.')
        got = self.outcome()
        self.assertEqual(([c["subject"] for c in got["reverts"]], len(got["follow_ups"])), (['Revert "Add lease.txt"'], 1))

    def test_d2_outcomes_are_asked_for_an_opened_finding_only(self):
        self.land()
        with mock.patch.object(gitops, "run_git", side_effect=AssertionError("git was asked")), \
                mock.patch.object(dream_signals, "outcome") as outcome:
            self.assertNotIn("outcomes", self.found("L1"))
            self.draft()
        outcome.assert_not_called()

    def test_d2_the_same_as_the_dreamers_signals(self):
        self.land()
        studio_lessons.commit(self.repo, "lease.txt", "changed\n", "Tidy the lease")
        got = self.outcome()
        (phase,) = dream_signals.nebula_signals(self.retry, {"worker-retry"})[0]["phases"]
        self.assertEqual({key: got[key] for key in ("merged", "reverts", "follow_ups")}, phase["outcome"])

    def test_d3_why_an_outcome_is_unknown(self):
        self.lease_lesson("worker-retry lease round 1")
        self.assertIn("hasn't landed", self.outcome()["reason"])
        self.land()

        def phase(**fields):
            state = self.retry.load_state()
            state["phases"]["lease"] |= fields
            self.retry.save_state(state)
        good = self.retry.load_state()
        orphan = studio_lessons.git(self.repo, "commit-tree", "-m", "Begin anew", "HEAD^{tree}")
        studio_lessons.git(self.repo, "branch", "rewritten", orphan)
        for change, words in ((lambda: phase(commit="b" * 40), "isn't in the repository any more"), (lambda: phase(commit="--output=x"), "hasn't landed"),
                              (lambda: phase(landed=False), "without landing"), (lambda: self.retry.save_state({**good, "base": "gone"}), "no branch gone"),
                              (lambda: self.retry.save_state({**good, "base": "rewritten"}), "rewritten shares no history"),
                              (lambda: self.retry.save_state({**good, "base": None}), "isn't recorded"),
                              (lambda: self.retry.save_state({**good, "phases": {}}), "doesn't mention"),
                              (lambda: self.retry.state_path.write_text("{"), "state.json can't be read")):
            with self.subTest(words=words):
                self.retry.save_state(good)
                change()
                got = self.outcome()
                self.assertIn(words, got["reason"])
                self.assertEqual((got["merged"], got["reverts"], got["follow_ups"]), (None, [], []))
                self.assertEqual(len(self.opened("L1")["sources"]), 3)

    def test_d3_git_that_hangs_is_given_up(self):
        self.land()
        with self.fake_git("exec sleep 60"), mock.patch.object(dream, "OUTCOME_SECONDS", 0.3):
            self.assertEqual(self.outcome()["reason"], "Git took too long to tell.")

    def test_d3_a_git_command_that_fails_is_no_clean_history(self):
        self.land()
        studio_lessons.commit(self.repo, "lease.txt", "changed\n", "Tidy the lease")
        with self.fake_git('for word; do [ "$word" = "$FAILS" ] && exit 128; done\nexec "$REAL" "$@"'):
            for command in ("log", "rev-list", "merge-base"):
                with self.subTest(command=command), mock.patch.dict(os.environ, {"FAILS": command}):
                    self.assertEqual(self.outcome()["reason"], "Git couldn't tell.")
                    (phase,) = dream_signals.nebula_signals(self.retry, {"worker-retry"})[0]["phases"]
                    self.assertEqual(phase["outcome"]["reverts"], [])   # the dreamer's signals raise nothing, as before
            self.assertEqual(len(self.outcome()["follow_ups"]), 1)

    def test_d3_git_that_fails_to_look_does_not_say_that_nothing_is_there(self):
        self.land()
        good = self.retry.load_state()
        landed = {**good, "phases": {"lease": {**good["phases"]["lease"], "commit": "b" * 40}}}
        for state, command, missing in ((landed, "cat-file", "The landed commit isn't in the repository any more."),
                                        ({**good, "base": "gone"}, "show-ref", "The repository has no branch gone.")):
            with self.subTest(command=command):
                self.retry.save_state(state)
                self.assertEqual(self.outcome()["reason"], missing)
                with self.fake_git('for word; do [ "$word" = "$FAILS" ] && exit 128; done\nexec "$REAL" "$@"'), \
                        mock.patch.dict(os.environ, {"FAILS": command}):
                    self.assertEqual(self.outcome()["reason"], "Git couldn't tell.")
        (self.repo / ".git" / "refs" / "heads" / "gone").write_text("damaged\n")
        self.assertEqual(self.outcome()["reason"], "Git couldn't tell.")

    def damaged(self, sha):
        """Damage a commit's file, then forbid to read it, for a loop to try each."""
        file = self.repo / ".git" / "objects" / sha[:2] / sha[2:]
        whole = file.read_bytes()
        file.chmod(0o600)
        file.write_bytes(b"damaged")
        yield "corrupt"
        if os.geteuid():   # root reads a forbidden file
            file.write_bytes(whole)
            file.chmod(0)
            yield "unreadable"

    def test_d3_a_commit_git_cannot_read_is_not_called_gone(self):
        self.land()
        self.lease_lesson("worker-retry lease round 1")
        for how in self.damaged(self.landed):
            with self.subTest(how=how):
                self.assertEqual(self.outcome()["reason"], "Git couldn't tell.")

    def test_d3_a_commit_git_cannot_read_leaves_the_other_phases_known(self):
        phases = ("lease", "renew", "drop")
        minutes = itertools.count()

        def next_minute():   # git goes by the times of commits when it decides how far to read
            at = f"{1764590400 + 60 * next(minutes)} +0000"
            return mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": at, "GIT_COMMITTER_DATE": at})
        for on_base in (False, True):
            self.retry = self.make("worker-retry", dict.fromkeys(phases, "passed"))
            for phase in phases:
                start(self.retry, phase)
                review(self.retry, phase, 1, "D1 it fails")
                with next_minute():
                    studio_lessons.land(self.retry, phase, f"{phase}-{on_base}.txt")
                for n in range(10):   # git reads a few commits more than it is asked about
                    with next_minute():
                        studio_lessons.commit(self.repo, "other.txt", f"{on_base} {phase} {n}\n", "Something else")
            self.lease_lesson(*(f"worker-retry {phase} round 1" for phase in phases))
            saved = self.retry.load_state()
            if not on_base:   # the phase was rebased, so its recorded commit is on no branch
                saved["phases"]["lease"]["commit"] = studio_lessons.git(self.repo, "commit-tree", "-m", "Before the rebase", "HEAD^{tree}")
            saved["phases"]["drop"]["commit"] = "b" * 40
            self.retry.save_state(saved)
            for how in self.damaged(saved["phases"]["lease"]["commit"]):
                with self.subTest(on_base=on_base, how=how):
                    lease, renew, drop = self.opened("L1")["outcomes"]
                    self.assertEqual((lease["merged"], lease["reason"]), (None, "Git couldn't tell."))
                    self.assertEqual((renew["merged"], renew["reason"]), (True, None))
                    self.assertEqual(drop["reason"], "The landed commit isn't in the repository any more.")

    def test_d3_a_lost_commit_leaves_the_other_phases_known(self):
        self.retry = self.make("worker-retry", {"lease": "passed", "renew": "passed"})
        for phase in ("lease", "renew"):
            start(self.retry, phase)
            review(self.retry, phase, 1, "D1 it fails")
            studio_lessons.land(self.retry, phase, f"{phase}.txt")
        self.lease_lesson("worker-retry lease round 1", "worker-retry renew round 1")
        studio_lessons.commit(self.repo, "renew.txt", "changed\n", "Tidy the renewal")
        good = self.retry.load_state()
        lost = {**good, "phases": {**good["phases"], "lease": {**good["phases"]["lease"], "commit": "b" * 40}}}
        for state, known in ((good, [True, True]), (lost, [False, True]), ({**good, "base_sha": "c" * 40}, [True, True])):
            with self.subTest(known=known):
                self.retry.save_state(state)
                lease, renew = self.opened("L1")["outcomes"]
                self.assertEqual([lease["merged"] is True, renew["merged"] is True], known)
                self.assertEqual(lease["reason"], None if known[0] else "The landed commit isn't in the repository any more.")
                self.assertEqual([c["subject"] for c in renew["follow_ups"]], ["Tidy the renewal"])

    def test_git_has_no_deadline_outside_its_context(self):
        with gitops.deadline(0), self.assertRaises(subprocess.TimeoutExpired):
            gitops.git("version", cwd=self.repo)
        self.assertIn("git version", gitops.git("version", cwd=self.repo))


class DraftTests(DreamCase, test_studio_server.ServerCase):
    TEXT = "Say \"no\" 'twice'\n\n$(touch hacked) `ls`\t\\n é 🙂\r\n  end\n"

    def setUp(self):
        super().setUp()
        self.lease_lesson("worker-retry lease round 1")

    def test_d5_a_text_survives_unchanged(self):
        made = self.draft(text=self.TEXT)
        self.assertRegex(made["id"], r"^d-[0-9a-f]{12}$")
        self.assertEqual(set(made), {"id", "request_id", "project", "finding", "finding_title", "text", "updated_at"})
        self.assertEqual((made["finding"], made["finding_title"], made["project"]), ("L1", LEASE, self.project))
        self.assertEqual(self.drafts(), {"drafts": [made], "messages": []})
        status, _, data = self.ask("POST", f"/api/drafts/{made['id']}", {"text": self.TEXT * 2})
        self.assertEqual((status, json.loads(data)["text"], self.drafts()["drafts"][0]["text"]), (200, self.TEXT * 2, self.TEXT * 2))
        path = store.studio_home() / "drafts" / f"{made['id']}.json"
        self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in (path, path.parent)], [0o600, 0o700])

    def test_d5_one_request_makes_one_draft_also_after_a_restart(self):
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            made = {d["id"] for d in pool.map(lambda _: self.draft(), range(4))}
        self.server = self.serve()
        self.lessons()   # the finding went away meanwhile
        made.add(self.draft(text="Another text")["id"])
        self.assertEqual((len(made), len(self.drafts()["drafts"])), (1, 1))
        self.draft(request="q-2", status=404)

    def test_d5_what_is_refused(self):
        made = self.draft(text="x" * 10_000)
        for text in ("", "x" * 10_001, None, 7, ["x"]):
            with self.subTest(text=str(text)[:5]):
                self.draft(request="q-2", text=text, status=400)
                self.assertRefused(self.ask("POST", f"/api/drafts/{made['id']}", {"text": text}), 400, "invalid")
        for request in (None, "", "a/b", "x" * 65):
            self.draft(request=request, status=400)
        self.draft(request="q-2", finding="L9", status=404)
        self.draft(request="q-2", project="nowhere", status=404)
        for id in ("d-000000000000", "..%2F..%2Fconfig", "config", made["id"][:-1]):
            for action, body in (("", {"text": "x"}), ("/delete", {})):
                self.assertRefused(self.ask("POST", f"/api/drafts/{id}{action}", body), 404, "not-found")
        self.assertEqual([d["id"] for d in self.drafts()["drafts"]], [made["id"]])

    def test_d3_a_damaged_draft_hides_no_other_and_can_be_deleted(self):
        good, bad = self.draft(), self.draft(request="q-2")
        (store.studio_home() / "drafts" / f"{bad['id']}.json").write_text("{")
        got = self.drafts()
        self.assertEqual([d["id"] for d in got["drafts"]], [good["id"]])
        self.assertIn(bad["id"], got["messages"][0])
        self.assertEqual(self.ask("POST", f"/api/drafts/{bad['id']}/delete")[0], 200)
        self.assertEqual(self.drafts(), {"drafts": [good], "messages": []})

    def test_d6_drafts_touch_nothing_else_and_ask_rex_nothing(self):
        home = self.neb.dir.parent
        before, asked = [studio_lessons.tree(p) for p in (home, self.repo)], self.fake.calls()
        made = self.draft(text=self.TEXT)
        self.ask("POST", f"/api/drafts/{made['id']}", {"text": "Shorter"})
        self.assertEqual(self.ask("POST", f"/api/drafts/{made['id']}/delete")[0], 200)
        self.assertEqual(self.drafts()["drafts"], [])
        self.dream()
        self.opened("L1")
        self.assertEqual([studio_lessons.tree(p) for p in (home, self.repo)], before)
        self.assertEqual(self.fake.calls(), asked)


class LeftoverTests(test_studio_evidence.RunCase, test_studio_server.ServerCase):
    def test_repeating_a_handed_over_run_without_a_listener_queues_nothing(self):
        revision = self.approve()
        self.listen()
        body = {"revision": revision, "again": False}
        first = self.post("/run", body)
        (self.neb.dir / "listener.json").unlink()
        self.assertEqual(self.post("/run", body)["handover"], first["handover"])
        with mock.patch.object(test_studio_evidence.runs, "PATIENCE", -10):   # it counts as overdue
            self.assertEqual(self.post("/run", {**body, "again": True})["route"], "command")
        self.assertEqual([e["n"] for e in self.approved_events()], [1])
        self.assertFalse(view.listening(self.neb))


class FactsTests(test_studio_plan.PlanCase, test_studio_server.ServerCase):
    def test_a_value_that_becomes_a_list_is_a_change(self):
        self.edit("phases/02-backoff.md", "depends_on:", "owner: nobody\ndepends_on:")
        self.post("/reviewed", {"revision": self.look()})
        self.edit("phases/02-backoff.md", "owner: nobody", "owner: [nobody]")
        self.look()
        old, new = self.changed()[revisions.FACTS]
        self.assertEqual(("`owner`: `nobody`" in "".join(old), "`owner`: [`nobody`]" in "".join(new)), (True, True))


if __name__ == "__main__":
    unittest.main()
