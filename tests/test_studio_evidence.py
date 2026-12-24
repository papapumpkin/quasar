"""Tests for the evidence Studio reads from a run's records, for starting a run, and for their
routes. The runs are real ones, made with quasar's commands and no agent. The screens are in
test_studio_evidence_web.py.

Run: python3 tests/run.py test_studio_evidence"""

import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_run  # noqa: E402
import studio_world  # noqa: E402
import test_quasar  # noqa: E402
import test_studio_plan  # noqa: E402
import test_studio_server  # noqa: E402
from quasar_core import ledger  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import review_records  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import StudioError  # noqa: E402
from quasar_core.studio import evidence  # noqa: E402
from quasar_core.studio import records  # noqa: E402
from quasar_core.studio import revisions  # noqa: E402
from quasar_core.studio import runs  # noqa: E402
from quasar_core.studio import server  # noqa: E402
from quasar_core.studio import store  # noqa: E402
from quasar_core.studio import times  # noqa: E402
from quasar_core.studio import watching  # noqa: E402

NAME = studio_run.NAME
FAILED = studio_run.FAILED
ENTRY = {"kind", "at", "sha", "ok", "round", "summary", "failed_commands", "findings", "record", "problem", "landed_as", "outcome"}


class RunCase:
    """What the tests of runs share, for a ServerCase: the retry-policy nebula at its second revision."""

    def setUp(self):
        super().setUp()
        self.write(2)
        self.api = f"/api/nebulas/{self.project}/{NAME}"
        self.run_ = studio_run.Run(self.run_cli)

    def post(self, path, body=None, status=200):
        got, _, data = self.ask("POST", self.api + path, body)
        self.assertEqual(got, status, data)
        return json.loads(data)

    def fail_review(self):
        """Classify has landed; backoff passes its check and fails its review: the commit."""
        self.run_.pass_phase("classify")
        self.run_.start("backoff")
        sha = self.run_.commit("backoff", "upload-defect.sh")
        self.run_.command("check", "backoff")
        self.run_.review("backoff", sha, "fail", FAILED)
        return sha

    def repair(self):
        sha = self.run_.commit("backoff")
        self.run_.command("check", "backoff")
        self.run_.review("backoff", sha, "pass", studio_run.PASSED["backoff"])
        return sha

    def approve(self):
        self.age()
        return nebula_store.approve_nebula(self.neb, self.neb.fingerprint())["fingerprint"]

    def listen(self):
        """An agent waits in `quasar view --wait`: this process stands for it."""
        (self.neb.dir / "listener.json").write_text(json.dumps({"pid": os.getpid()}))

    def approved_events(self):
        return [e for e in view.load_events(self.neb) if e["kind"] == "approved"]


class EvidenceCase(RunCase, test_studio_server.ServerCase):
    def evidence(self, phase="backoff", query=""):
        return self.get_json(f"{self.api}/phases/{phase}/evidence{query}")

    def entries(self, kind=None, phase="backoff"):
        return [e for e in evidence.timeline(self.neb, phase)["entries"] if kind in (None, e["kind"])]

    def results(self, round=None, phase="backoff"):
        return [c["result"] for c in evidence.criteria(self.neb, phase, round)["criteria"]]

    def edit_ledger(self, change):
        """Rewrite the ledger with `change(event)` in place of each event, or without it for None."""
        path = self.neb.dir / "ledger.jsonl"
        events = [change(json.loads(line)) for line in path.read_text().splitlines()]
        path.write_text("".join(json.dumps(e) + "\n" for e in events if e))


class HistoryTests(EvidenceCase):
    def test_e4_green_checks_and_a_failed_review_of_one_commit(self):
        sha = self.fail_review()
        got = self.evidence()
        self.assertEqual(got["timeline"]["unreadable_lines"], 0)
        start, check, review = got["timeline"]["entries"]
        self.assertEqual([set(start), set(check), set(review)], [ENTRY, ENTRY, ENTRY | {"spec_hash"}])
        self.assertEqual([e["kind"] for e in (start, check, review)], ["start", "check", "review"])
        self.assertEqual((check["ok"], check["sha"], check["record"]), (True, sha, {"kind": "proof", "number": 1}))
        self.assertEqual((review["ok"], review["sha"], review["round"], review["problem"]), (False, sha, 1, None))
        self.assertIn("expected 3 attempts, observed 4", review["findings"]["failed_criteria"][0])
        found = got["criteria"]
        self.assertEqual((found["round"], found["sha"], found["older"], found["unlinked"]), (1, sha, None, []))
        first, second = found["criteria"]
        self.assertEqual((first["n"], first["result"], second["n"], second["result"]), (1, "fail", 2, "pass"))
        self.assertIn("at most three times in total", first["text"])
        self.assertIn("expected 3 attempts, observed 4 with `sh upload.sh 429`", first["words"])

    def test_e4_the_first_round_stays_after_a_repair(self):
        first = self.fail_review()
        proof = (self.neb.dir / "proofs" / "backoff.md").read_text()
        second = self.repair()
        self.assertNotEqual(first, second)
        self.assertEqual([(e["round"], e["sha"], e["ok"]) for e in self.entries("review")], [(1, first, False), (2, second, True)])
        self.assertEqual([e["record"]["number"] for e in self.entries("check")], [1, 2])
        got = self.evidence()["criteria"]
        self.assertEqual((got["round"], got["sha"], got["older"], [c["result"] for c in got["criteria"]]), (2, second, None, ["pass"] * 2))
        old = self.evidence(query="?round=1")["criteria"]
        self.assertEqual((old["round"], old["sha"], old["older"], old["criteria"][0]["result"]), (1, first, "earlier-commit", "fail"))
        address = f"{self.api}/phases/backoff/evidence"
        self.assertIn("observed 4", self.get_json(f"{address}/review/1")["text"])
        self.assertEqual(self.get_json(f"{address}/proof/1")["text"], proof)
        self.assertIn(second, self.get_json(f"{address}/latest-proof/0")["text"])
        self.assertRefused(self.ask("GET", f"{address}?round=7"), 404, "not-found")

    def test_e5_only_numbered_lines_are_results(self):
        self.fail_review()
        report = ("VERDICT: FAIL\nCriteria:\n- **[PASS] D2** wrapped\n  over two lines\n  - [FAIL] D1 nested\n- [FAIL] No number: x\n"
                  "- [PASS] D9 no such item\n- a remark\nProof: PASS: fine\nBlocking issues:\n- [FAIL] D1 not a criterion\n")
        self.run_.review("backoff", self.run_.git("backoff", "rev-parse", "HEAD"), "fail", report)
        got = evidence.criteria(self.neb, "backoff")
        self.assertEqual([(c["result"], c["words"]) for c in got["criteria"]],
                         [("not-reviewed", ""), ("pass", "wrapped over two lines - [FAIL] D1 nested")])
        self.assertEqual(got["unlinked"], ["[FAIL] No number: x", "[PASS] D9 no such item", "a remark"])

    def test_e5_failed_lines_are_read_as_quasar_reads_them(self):
        for report in (FAILED, "Criteria:\n\n  - [FAIL] D1 a\n    b\n\n    c\n - [FAIL] D2 d\n   e\n\ntext\n  f\n- [FAIL] D3 g\nProof: FAIL: h\n"):
            failed = [c for c in evidence._criteria_lines(report) if c.startswith("[FAIL]")]
            self.assertEqual(failed, review_records.review_findings(report)["failed_criteria"])
            self.assertTrue(failed)

    def test_e5_results_of_an_earlier_spec_are_marked(self):
        self.fail_review()
        self.edit("phases/02-backoff.md", "gets one attempt", "gets a single attempt")
        self.assertEqual(evidence.criteria(self.neb, "backoff")["older"], "earlier-spec")
        self.run_.command("start", "backoff")   # accepts the new spec; the review is still the old one's
        self.assertEqual(evidence.criteria(self.neb, "backoff")["older"], "earlier-spec")
        self.edit("phases/02-backoff.md", "gets a single attempt", "gets one attempt")
        self.assertIsNone(evidence.criteria(self.neb, "backoff")["older"])
        self.edit_ledger(lambda e: {k: v for k, v in e.items() if k != "spec_hash"})
        self.assertEqual(evidence.criteria(self.neb, "backoff")["older"], "earlier-spec")   # unknown

    def test_e5_a_newer_check_makes_a_review_an_earlier_commits(self):
        first = self.fail_review()
        second = self.run_.commit("backoff")
        (self.run_.worktrees["backoff"] / "upload.sh").write_text("exit 1\n")
        self.run_.git("backoff", "commit", "-qam", "Break it")
        self.run_.command("check", "backoff", code=1)
        got = evidence.criteria(self.neb, "backoff")
        self.assertEqual((got["sha"], got["older"]), (first, "earlier-commit"))
        self.assertNotEqual(self.entries("check")[-1]["sha"], second)

    def test_e5_an_approval_carried_over_a_rebase(self):
        self.write_fork()
        self.run_.start("left")
        self.run_.start("right")
        shas = {}
        for pid in ("left", "right"):
            (self.run_.worktrees[pid] / f"{pid}.txt").write_text("x\n")
            self.run_.git(pid, "add", ".")
            self.run_.git(pid, "commit", "-qm", f"Add {pid}")
            shas[pid] = self.run_.git(pid, "rev-parse", "HEAD")
            self.run_.command("check", pid)
            self.run_.review(pid, shas[pid], "pass", "VERDICT: PASS\nCriteria:\n- [PASS] D1 it works\n")
        self.run_.command("land", "left", shas["left"])
        self.run_.command("land", "right", shas["right"], code=3)
        self.run_.git("right", "rebase", "-q", f"refs/heads/quasar/{self.run_.name}")
        landed = self.run_.git("right", "rev-parse", "HEAD")
        self.run_.command("check", "right")
        neb = nebula_store.Nebula("fork", self.repo)
        self.assertEqual(evidence.criteria(neb, "right")["older"], "earlier-commit")
        self.run_.command("land", "right", landed)
        entries = evidence.timeline(neb, "right")["entries"]
        (review,) = [e for e in entries if e["kind"] == "review"]
        self.assertEqual((review["sha"], review["landed_as"]), (shas["right"], landed))
        self.assertEqual([(e["ok"], e["outcome"]) for e in entries if e["kind"] == "land"], [(False, "behind"), (True, "landed")])
        got = evidence.criteria(neb, "right")
        self.assertEqual((got["older"], got["sha"], got["criteria"][0]["result"]), (None, shas["right"], "pass"))
        self.assertIsNone([e for e in evidence.timeline(neb, "left")["entries"] if e["kind"] == "review"][0]["landed_as"])

    def write_fork(self):
        """A nebula with two phases that can run at the same time."""
        neb = studio_world.nebula(self.repo, "fork", "Fork", {"left": "pending", "right": "pending"})
        (neb.dir / "ledger.jsonl").unlink()
        path = neb.phases_dir / "02-right.md"
        path.write_text(path.read_text().replace("depends_on: [left]", "depends_on: []"))
        self.run_ = studio_run.Run(self.run_cli, "fork")
        return neb


class DamageTests(EvidenceCase):
    def one(self, kind):
        return self.entries(kind)[-1]

    def test_e6_a_missing_or_changed_proof(self):
        self.fail_review()
        latest, kept = (self.neb.dir / "proofs" / name for name in ("backoff.md", "backoff/checks/001.md"))
        kept.unlink()
        self.assertEqual(self.one("check")["record"], {"kind": "latest-proof", "number": 0})   # it is the same proof
        latest.write_text(latest.read_text() + "edited\n")
        check = self.one("check")
        self.assertEqual((check["ok"], check["record"], check["problem"]), (True, None, "The proof of this check is missing."))
        kept.parent.rmdir()
        self.assertIn("not kept by this version", self.one("check")["problem"])

    def test_e6_a_failed_check_keeps_no_output(self):
        self.fail_review()
        (self.run_.worktrees["backoff"] / "upload.sh").write_text("exit 1\n")
        self.run_.git("backoff", "commit", "-qam", "Break it")
        self.run_.command("check", "backoff", code=1)
        check = self.one("check")
        self.assertEqual((check["ok"], check["record"]), (False, None))
        self.assertIn("isn't kept", check["problem"])
        self.assertEqual(len(check["failed_commands"]), 1)
        self.assertIn("sh upload.sh 500", check["failed_commands"][0])

    def test_e6_each_damage_of_a_report_is_named_and_the_ledger_decides(self):
        sha = self.fail_review()
        self.repair()
        path = self.neb.dir / "reviews" / "backoff" / "002.md"
        whole = path.read_bytes()
        for data, words in ((None, "is missing"), (b"\xff\xfe", "isn't readable text"), (whole.partition(b"\n")[2], "doesn't begin with its verdict"),
                            (whole.replace(b"Verdict: pass", b"Verdict: fail"), "says fail at"),
                            (f"Verdict: pass at {sha}\n".encode() + whole.partition(b"\n")[2], "isn't what the history says")):
            with self.subTest(words=words):
                path.unlink() if data is None else path.write_bytes(data)
                review = self.one("review")
                self.assertEqual((review["ok"], review["round"], review["findings"]), (True, 2, None))
                self.assertIn(words, review["problem"])
                self.assertEqual(self.results(), ["not-reviewed"] * 2)
                self.assertEqual(self.results(1), ["fail", "pass"])

    def test_e6_a_review_without_a_report(self):
        sha = self.fail_review()
        self.run_.review("backoff", sha, "fail", None)
        review = self.one("review")
        self.assertEqual((review["ok"], review["round"], review["record"]), (False, None, None))
        self.assertIn("without a report", review["problem"])
        got = evidence.criteria(self.neb, "backoff")
        self.assertEqual((got["round"], got["sha"], {c["result"] for c in got["criteria"]}), (None, sha, {"not-reviewed"}))

    def test_e6_without_a_ledger_the_records_still_speak(self):
        sha = self.fail_review()
        (self.neb.dir / "ledger.jsonl").unlink()
        check, review = self.entries()
        self.assertEqual((check["kind"], check["at"], check["sha"], check["record"]["kind"]), ("check", None, sha, "latest-proof"))
        self.assertEqual((review["ok"], review["at"], review["round"], review["sha"]), (False, None, 1, sha))
        self.assertIn("history doesn't mention it", review["summary"])
        got = evidence.criteria(self.neb, "backoff")
        self.assertEqual((got["older"], got["criteria"][0]["result"]), ("earlier-spec", "fail"))
        (self.neb.dir / "reviews" / "backoff" / "001.md").write_text("Something else")
        review = self.entries("review")[0]
        self.assertEqual((review["ok"], review["problem"]), (None, "The report of review 1 doesn't begin with its verdict."))
        shutil.rmtree(self.neb.dir / "reviews")
        shutil.rmtree(self.neb.dir / "proofs")
        self.assertEqual(evidence.timeline(self.neb, "backoff"), {"entries": [], "unreadable_lines": 0})
        self.assertEqual(self.results(), ["not-reviewed"] * 2)

    def test_e6_unreadable_lines_are_counted_and_their_report_still_shows(self):
        self.fail_review()
        self.repair()
        path = self.neb.dir / "ledger.jsonl"
        path.write_text("".join(line[:30] + "\n" if '"verdict": "fail"' in line else line for line in path.read_text().splitlines(True)) + "[]\n")
        got = evidence.timeline(self.neb, "backoff")
        self.assertEqual(got["unreadable_lines"], 2)
        self.assertEqual([(e["round"], e["ok"]) for e in got["entries"] if e["kind"] == "review"], [(1, False), (2, True)])

    def test_e6_a_restart_keeps_the_rounds_before_it(self):
        first = self.fail_review()
        proof = (self.neb.dir / "proofs" / "backoff.md").read_text()
        self.run_.command("clean", "--all")
        self.run_.start("backoff")
        self.repair()
        self.assertEqual([e["kind"] for e in self.entries()], ["start", "check", "review", "restart", "check", "review"])
        self.assertIn("cleaned up", self.one("restart")["summary"])
        self.assertEqual((self.entries("review")[0]["sha"], self.results(1)), (first, ["fail", "pass"]))
        shutil.rmtree(self.neb.dir / "proofs" / "backoff" / "checks")
        self.assertEqual(self.entries("check")[0]["record"], {"kind": "archived-proof", "number": 0})
        self.assertEqual(self.get_json(f"{self.api}/phases/backoff/evidence/archived-proof/0")["text"], proof)

    def test_e6_a_defect_report_and_its_damage(self):
        self.run_.pass_phase("classify")
        self.run_.start("backoff")
        report = self.neb.dir.parent / "report.md"
        report.write_text("SPEC-DEFECT\nCriterion: D1\n")
        self.run_.command("set", "backoff", "spec-defect", "--note", "429 and 500 differ", "--report", str(report))
        defect = self.one("defect")
        self.assertEqual((defect["round"], defect["summary"], defect["problem"], defect["record"]),
                         (1, "429 and 500 differ", None, {"kind": "defect", "number": 1}))
        self.assertEqual(self.get_json(f"{self.api}/run")["reports"], {"backoff": 1})
        (self.neb.dir / "defects" / "backoff" / "001.md").unlink()
        self.assertEqual(self.one("defect")["problem"], "Report 1 is missing.")
        self.assertEqual(self.get_json(f"{self.api}/run")["reports"], {"backoff": None})


class RecordTests(EvidenceCase):
    def record(self, kind, number=1, query="", phase="backoff"):
        return self.ask("GET", f"{self.api}/phases/{phase}/evidence/{kind}/{number}{query}")

    def test_e7_no_symlink_on_the_way_is_followed(self):
        self.fail_review()
        secret = self.repo.parent / "secret"
        secret.mkdir()
        (secret / "001.md").write_text("private")
        self.assertEqual(self.record("review")[0], 200)
        folder = self.neb.dir / "reviews" / "backoff"
        (folder / "001.md").unlink()
        (folder / "001.md").symlink_to(secret / "001.md")
        self.assertRefused(self.record("review"), 403, "refused")
        self.assertIn("symlink", self.entries("review")[0]["problem"])
        shutil.rmtree(folder)
        folder.symlink_to(secret)
        self.assertRefused(self.record("review"), 403, "refused")
        shutil.move(self.neb.dir / "proofs", self.neb.dir / "moved")
        (self.neb.dir / "proofs").symlink_to(self.neb.dir / "moved")
        self.assertRefused(self.record("latest-proof", 0), 403, "refused")
        self.assertRefused(self.record("proof"), 403, "refused")
        self.assertNotIn("private", json.dumps(self.evidence()))

    def test_e7_only_records_have_an_address(self):
        self.fail_review()
        for kind, number, phase in (("state", 1, "backoff"), ("review", 1, ".."), ("review", 1, "%2e%2e%2fclassify"), ("latest-proof", 1, "backoff"),
                                    ("review", 9, "backoff")):
            with self.subTest(kind=kind, phase=phase):
                self.assertRefused(self.record(kind, number, phase=phase), 404, "not-found")
        for number, query in (("-1", ""), ("1000", ""), ("x", ""), (1, "?offset=-1"), (1, "?offset=a")):
            self.assertRefused(self.record("review", number, query), 400, "invalid")
        for phase in ("..", "nobody"):
            self.assertRefused(self.ask("GET", f"{self.api}/phases/{phase}/evidence"), 404, "not-found")

    def test_e7_a_long_record_loads_in_parts_of_whole_characters(self):
        text = "a" + "\u00e9\u20ac\U0001f600" * 60_000
        self.put("proofs/backoff.md", text)
        offset, parts = 0, []
        while offset is not None:
            status, _, data = self.record("latest-proof", 0, f"?offset={offset}")
            got = json.loads(data)
            self.assertEqual((status, got["offset"], got["size"]), (200, offset, len(text.encode())))
            self.assertLessEqual(len(got["text"].encode()), 200_000)
            parts.append(got["text"])
            offset = got["next"]
        self.assertEqual(len(parts), 3)
        self.assertEqual("".join(parts), text)

    def test_a_changed_file_is_read_again(self):
        self.put("reviews/backoff/001.md", "one")
        place = records.place("review", "backoff", 1)
        self.assertEqual(records.parsed(self.neb.dir, place, bytes.decode), "one")
        self.put("reviews/backoff/001.md", "two")
        self.assertEqual(records.parsed(self.neb.dir, place, bytes.decode), "two")


class ResultsTests(EvidenceCase):
    def test_e11_recent_results_with_disagreements_first(self):
        self.fail_review()
        old = studio_world.SHA
        for name, sha, ago in (("agree", "b" * 40, -50), ("older", old, 900)):
            neb = studio_world.nebula(self.repo, name, name, {"a": "running"})
            events = [studio_world.event("check", "a", ago + 1, ok=True, sha=old),
                      studio_world.event("review", "a", ago, verdict="fail", sha=sha)]
            (neb.dir / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        results = self.get_json("/api/evidence")["results"]
        self.assertEqual([(r["nebula"], r["phase"], r["disagrees"]) for r in results],
                         [(NAME, "backoff", True), ("older", "a", True), ("agree", "a", False), (NAME, "classify", False)])
        first = results[0]
        self.assertEqual(set(first), {"project", "nebula", "phase", "title", "at", "sha", "check", "review", "disagrees"})
        self.assertEqual((first["check"]["ok"], first["review"]["ok"], first["title"]), (True, False, "Limit the attempts of one upload"))
        self.repair()
        self.assertEqual([r["nebula"] for r in self.get_json("/api/evidence")["results"] if r["disagrees"]], ["older"])

    def test_e11_only_the_newest_fifty(self):
        phases = {f"p{n}": "running" for n in range(60)}
        neb = studio_world.nebula(self.repo, "wide", "Wide", phases)
        (neb.dir / "ledger.jsonl").write_text("".join(json.dumps(studio_world.event("check", pid, 100 + n, ok=True, sha="c" * 40)) + "\n"
                                                      for n, pid in enumerate(phases)))
        got = self.get_json("/api/evidence")["results"]
        self.assertEqual([r["phase"] for r in got], [f"p{n}" for n in range(50)])
        self.assertIsNone(got[0]["review"])


class StartTests(EvidenceCase):
    def start(self, again=False, status=200, revision=None):
        return self.post("/run", {"revision": revision or self.neb.fingerprint(), "again": again}, status)

    def saved(self):
        return store.read_json(runs.FILE, None)

    def change(self, **fields):
        store.write_json(runs.FILE, [{**self.saved()[0], **fields}])

    def test_e2_with_a_listener_one_event_however_often(self):
        revision = self.approve()
        self.listen()
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            got = list(pool.map(lambda _: self.start(), range(4)))
        self.assertEqual([e["n"] for e in self.approved_events()], [1])
        self.server = self.serve()   # as after a restart
        got.append(self.start())
        self.assertEqual({(g["route"], g["handover"]["event"]) for g in got}, {("event", 1)})
        self.assertEqual(len(self.approved_events()), 1)
        self.assertEqual(got[0]["handover"], {"project": self.project, "nebula": NAME, "revision": revision, "at": got[0]["handover"]["at"],
                                              "event": 1, "seen_at": None})
        self.assertTrue(got[0]["commands"])
        self.assertFalse((self.neb.dir / "ledger.jsonl").exists())
        self.assertIn(f"Start the quasar:run skill for {NAME} now", view.format_events(self.neb, view.take_events(self.neb)))
        seen = self.get_json(f"{self.api}/run")["handover"]["seen_at"]
        self.assertTrue(times.is_utc(seen))
        self.assertEqual(self.saved()[0]["seen_at"], seen)

    def test_e2_without_a_listener_nothing_is_written(self):
        self.approve()
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.neb.dir.rglob("*") if p.is_file()}
        got = self.start()
        self.assertEqual((got["route"], got["handover"]), ("command", None))
        self.assertEqual([c["command"] for c in got["commands"]], [f"/quasar:run {NAME}", f"$quasar:run {NAME}"])
        self.assertIsNone(self.saved())
        self.assertEqual({p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.neb.dir.rglob("*") if p.is_file()}, before)

    def test_e2_an_event_of_the_old_page_is_the_handover(self):
        self.approve()
        view.record_approval(self.neb)
        view.take_events(self.neb)
        for waiting in (False, True):
            if waiting:
                self.listen()
            got = self.start()
            self.assertEqual((got["route"], got["handover"]["event"]), ("event", 1))
            self.assertTrue(got["handover"]["seen_at"] and got["commands"])
        self.assertEqual(len(self.approved_events()), 1)

    def test_e2_an_event_older_than_the_approval_is_none(self):
        view.record_approval(self.neb)
        self.put("events.json", (self.neb.dir / "events.json").read_text().replace('"at": "20', '"at": "19'))
        self.approve()
        self.assertEqual(self.start()["route"], "command")
        self.listen()
        self.assertEqual(self.start()["handover"]["event"], 2)

    def test_e2_a_handover_whose_event_was_never_noted(self):
        self.approve()
        self.listen()
        with mock.patch.object(view, "record_approval", side_effect=OSError):
            self.start(status=500)
        self.assertIsNone(self.saved()[0]["event"])
        (self.neb.dir / "listener.json").unlink()
        got = self.start()   # nobody waits
        self.assertEqual((got["route"], self.saved()[0]["event"], self.approved_events()), ("command", None, []))
        self.listen()
        self.assertEqual((self.start()["route"], self.saved()[0]["event"]), ("event", 1))
        self.change(event=None)   # the event was queued, but not noted
        self.assertEqual((self.start()["route"], self.saved()[0]["event"], len(self.approved_events())), ("event", 1, 1))

    def test_e3_handing_over_again_waits_three_minutes(self):
        self.approve()
        self.listen()
        self.start()
        self.assertFalse(self.get_json(f"{self.api}/run")["overdue"])
        self.assertIn("less than 3 minutes ago", self.start(again=True, status=409)["error"])
        self.change(at=times.utc(0))
        self.assertTrue(self.get_json(f"{self.api}/run")["overdue"])
        self.assertEqual(self.start()["handover"]["event"], 1)   # only `again` repeats it
        (self.neb.dir / "listener.json").unlink()
        self.assertEqual(self.start(again=True)["route"], "command")
        self.assertEqual(len(self.approved_events()), 1)
        self.listen()
        self.assertEqual(self.start(again=True)["handover"]["event"], 2)
        self.start(again=True, status=409)

    def test_e3_a_crash_while_handing_over_again_does_not_take_the_first_event_for_it(self):
        self.approve()
        self.listen()
        self.start()
        events = json.loads((self.neb.dir / "events.json").read_text())
        events["events"][0]["at"] = times.utc(0)
        self.put("events.json", events)
        self.change(at=times.utc(60), event=None)
        self.assertEqual(self.start()["handover"]["event"], 2)

    def test_e2_only_an_approved_plan_that_has_not_started(self):
        self.listen()
        draft = self.neb.fingerprint()
        self.assertIn("isn't approved", self.start(status=409)["error"])
        self.approve()
        self.assertIn("plan changed", self.start(status=409, revision="0" * 64)["error"])
        self.edit("nebula.md", "Use only", "Only use")
        self.assertIn("plan changed", self.start(status=409, revision=draft)["error"])
        self.assertIn("isn't approved", self.start(status=409)["error"])
        self.approve()
        self.run_.start("classify")
        self.assertIn("started already", self.start(status=409)["error"])
        self.assertIn("started already", self.start(status=409, again=True)["error"])
        self.assertEqual((self.approved_events(), self.saved()), ([], None))
        self.post("/run", {"revision": 1}, 400)
        self.post("/run", {"revision": draft, "again": "yes"}, 400)

    def test_e2_the_command_is_the_linked_agents(self):
        self.approve()
        services = self.server.services
        made = services.sessions.launch("r-1", services.config.project(self.project), "codex", "x")
        services.sessions.link_nebula(made["id"], NAME)
        self.assertEqual(self.start()["commands"], [{"agent": "codex", "label": "Codex", "command": f"$quasar:run {NAME}"}])

    def test_a_damaged_file_of_handovers_is_said_and_kept(self):
        self.approve()
        self.listen()
        store.write_json(runs.FILE, [{"project": 1}])
        self.assertIn("runs.json is damaged", self.start(status=503)["error"])
        self.assertEqual((self.saved(), self.approved_events()), ([{"project": 1}], []))

    def test_e8_no_route_runs_a_command_check_review_or_land(self):
        posts = {r.pattern.removeprefix("/api/nebulas/<project>/<name>") for r in server.routes()
                 if r.method == "POST" and r.pattern.startswith("/api/nebulas/")}
        self.assertEqual(posts, {"/run", "/approve", "/reviewed", "/comments", "/comments/<id>/reply", "/comments/<id>/resolve",
                                 "/comments/send"})
        self.approve()
        self.listen()
        marker = self.repo.parent / "marker"
        with mock.patch.object(subprocess, "Popen", wraps=subprocess.Popen) as spawned:
            self.post("/run", {"revision": self.neb.fingerprint(), "command": f"touch {marker}", "commands": [f"touch {marker}"], "phase": "classify"})
            self.evidence("classify")
        self.assertEqual({Path(c.args[0][0]).name for c in spawned.call_args_list}, {"git"})   # which repository this is
        self.assertFalse(marker.exists())
        for path in ("/phases/classify/evidence", "/phases/classify/check", "/phases/classify/review", "/phases/classify/land"):
            self.assertRefused(self.ask("POST", self.api + path, {}), 404, "not-found")
        self.assertEqual(ledger.read_ledger(self.neb.dir), [])


class PlanLeftoverTests(test_studio_plan.PlanCase, test_studio_server.ServerCase):
    def test_every_frontmatter_key_no_section_shows_is_a_fact(self):
        for name, old, new, words in (
                ("nebula.md", "pr: none", "pr: single", "`pr`: `single`"),
                ("nebula.md", "pr: single", "pr: single\ntimeout: 900", "`timeout`: `900`"),
                ("nebula.md", "pr: single", "pr: single\nsetup: []", "`setup`: []"),
                ("phases/02-backoff.md", "depends_on:", "proof_labels: [first, second]\ndepends_on:", "`proof_labels`: [`first`, `second`]"),
                ("phases/02-backoff.md", "depends_on:", "lands: true\ndepends_on:", "`lands`: `true`"),
                ("phases/02-backoff.md", "depends_on:", "owner: nobody\ndepends_on:", "`owner`: `nobody`"),
                ("phases/02-backoff.md", "owner: nobody", "owner: [nobody]", "`owner`: [`nobody`]")):
            with self.subTest(new=new):
                self.post("/reviewed", {"revision": self.look()})
                self.edit(name, old, new)
                self.look()
                self.assertIn(words, "\n".join(self.changed()[revisions.FACTS][1]))
        self.post("/reviewed", {"revision": self.look()})
        self.edit("nebula.md", "timeout: 900", "timeout: 900   # seconds")
        self.look()
        got = self.changes()
        self.assertEqual((got["changes"], "facts_left_out" in got), ([], False))

    def test_a_revision_stored_in_the_old_form_does_not_look_changed(self):
        first = self.look()
        path = self.home / f"{first}.json"
        kept = json.loads(path.read_text())
        for s in kept["sections"]:
            if s["id"] == revisions.FACTS:
                del s["form"]
                s["text"] = "- Base: the old form"
        path.write_text(json.dumps(kept))
        self.assertEqual(self.changes()["changes"], [])
        self.edit("nebula.md", "Use only", "Only use")
        self.look()
        got = self.changes()
        self.assertEqual(([c["section"] for c in got["changes"]], got["facts_left_out"]), (["constraints"], True))

    def test_the_server_says_which_sections_are_phases(self):
        self.edit("nebula.md", "## Constraints", "## Phase 1: Background\nLong ago.\n\n## Constraints")
        cards = [s["id"] for s in self.get_json(f"{self.api}/plan")["sections"] if s["card"]]
        self.assertEqual(cards, ["phase-classify", "phase-backoff", "phase-recovery"])


class WatchTests(unittest.TestCase):
    def test_a_repeated_error_is_logged_when_it_changes(self):
        outcomes, logged, stopping = [KeyError, KeyError, ValueError, ValueError, None, ValueError], [], threading.Event()

        def look():
            outcome = outcomes.pop(0)
            if not outcomes:
                stopping.set()
            if outcome:
                raise outcome("/work/orchestrator")
        look.__qualname__ = "look"
        watching.watch(look, stopping, 0.001, logged.append)
        self.assertEqual(logged, ["look failed: KeyError", "look failed: ValueError", "look failed: ValueError"])


if __name__ == "__main__":
    unittest.main()
