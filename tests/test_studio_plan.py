"""Tests for Studio's record of a plan's revisions and the routes about the plan, its changes,
comments and approval. The screens are in test_studio_plan_web.py.

Run: python3 tests/run.py test_studio_plan"""

import concurrent.futures
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_fixture  # noqa: E402
import studio_world  # noqa: E402
import test_studio_server  # noqa: E402
import test_studio_state  # noqa: E402
from quasar_core import review_doc  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import linker  # noqa: E402
from quasar_core.studio import revisions  # noqa: E402
from quasar_core.studio import service  # noqa: E402, F401  registers every route
from quasar_core.studio import state  # noqa: E402
from quasar_core.studio import store  # noqa: E402

NAME, SHA = test_studio_state.NAME, test_studio_state.SHA
UNKNOWN = "f" * 64
# What the second fixture revision replaces, by section: the lines taken out and those put in.
REPLACED = {
    "constraints": (["- Make three retries after a failed upload.", "- Stop on every 4xx response."],
                    ["- Make three total attempts, including the first.",
                     "- Retry HTTP 429 using Retry-After. Stop on every other 4xx response."]),
    "phase-backoff-done-when": (["- An upload is retried three times."],
                                ["- An upload is attempted at most three times in total, the first attempt included, "
                                 "for every retried status."]),
    "phase-backoff-checks": (["test \"$(sh upload.sh 500 | grep -c '^attempt ')\" -eq 4 # quasar-lint: allow short-pattern"],
                             ["test \"$(sh upload.sh 500 | grep -c '^attempt ')\" -eq 3 # quasar-lint: allow short-pattern"]),
}


class PlanCase:
    """What the tests of plans share, for a ServerCase."""

    def setUp(self):
        super().setUp()
        self.api = f"/api/nebulas/{self.project}/{NAME}"
        self.kept = self.server.services.revisions
        self.home = store.studio_home() / "revisions" / self.project / NAME

    def post(self, path, body=None, status=200):
        got, _, data = self.ask("POST", self.api + path, body)
        self.assertEqual(got, status, data)
        return json.loads(data)

    def changes(self, query=""):
        return self.get_json(f"{self.api}/changes{query}")

    def changed(self, query=""):
        """The changed sections: the lines taken out and those put in."""
        return {c["section"]: tuple([line["text"] for line in c["lines"] if line["op"] == op] for op in "-+")
                for c in self.changes(query)["changes"]}

    def revise(self, revision):
        """Write a fixture revision and have the watcher see it; its fingerprint."""
        self.write(revision)
        self.kept.look()
        return self.neb.fingerprint()

    def look(self):
        self.age()
        self.kept.look()
        return self.neb.fingerprint()

    def index(self):
        return json.loads((self.home / "index.json").read_text())

    def comment(self, body="Why three?", request="q-1", status=200, **fields):
        return self.post("/comments", {"request_id": request, "body": body, "quote": "", "section": "Constraints",
                                       "section_id": "constraints", "revision": self.neb.fingerprint(), **fields}, status)

    def stored(self):
        return view.load_comments(self.neb)

    def record_run(self):
        """A review, proof and judgement of a phase, as a run leaves them."""
        self.put("reviews/classify.md", f"Verdict: pass at {SHA}\nCriteria:\n- [PASS] D1 it stops\n")
        self.put("proofs/classify.md", f"Commit: `{SHA}`\n\n## `ls`\n\nexit 0\n\n````text\nout\n````\n")
        self.put("judgements/classify.jsonl", json.dumps({"kind": "judge", "sha": SHA, "error": "no answer"}) + "\n")
        self.record({"classify": "running", "backoff": "pending", "recovery": "pending"},
                    classify={"commit": SHA, "note": "Two attempts so far", "counts": {"checks": 2}})


class RevisionTests(PlanCase, test_studio_server.ServerCase):
    def test_l1_the_plan_has_every_section_of_the_spec(self):
        self.edit("nebula.md", "pr: none", "pr: none\nbase: main")
        plan = self.get_json(f"{self.api}/plan")
        self.assertEqual((sorted(plan), plan["revision"]), (["revision", "sections", "warnings"], self.neb.fingerprint()))
        by_id = {s["id"]: s for s in plan["sections"]}
        for s in plan["sections"]:
            self.assertEqual(sorted(s), ["card", "html", "id", "parent", "path", "title"])
        self.assertIn("tried again a limited number of times", by_id["goal"]["html"])
        self.assertIn("<li>Stop on every 4xx response.</li>", by_id["constraints"]["html"])
        self.assertEqual((by_id["phase-backoff"]["title"], by_id["phase-backoff"]["parent"]),
                         ("Phase 2: Limit the attempts of one upload", None))
        self.assertEqual([s["title"] for s in plan["sections"] if s["parent"] == "phase-backoff"],
                         ["Goal", "Done when", "Out of scope", "Context", "Contracts", "Checks", "Proof commands"])
        facts = by_id[revisions.FACTS]["html"]
        self.assertIn("Base: <code>main</code>", facts)
        self.assertIn("<code>backoff</code>: Limit the attempts of one upload · depends on <code>classify</code> · lands", facts)
        self.edit("phases/02-backoff.md", "## Context", "## Background")
        plan = self.get_json(f"{self.api}/plan")
        self.assertEqual(plan["warnings"], ["02-backoff.md: no '## Context' section"])
        self.assertFalse({"needs-you", "warnings"} & {s["id"] for s in plan["sections"]})

    def test_l1_no_plan_and_an_unreadable_one_have_no_sections(self):
        nothing = {"revision": None, "sections": [], "warnings": []}
        (self.neb.dir.parent / "blank").mkdir()
        broken = studio_world.nebula(self.repo, "broken", "Broken", {"a": "pending"})
        (broken.dir / "state.json").write_text("{")
        for name in ("blank", "broken"):
            path = f"/api/nebulas/{self.project}/{name}"
            self.assertEqual(self.get_json(f"{path}/plan"), nothing)
            self.assertEqual(self.get_json(f"{path}/changes"), {"from": None, "to": None, "basis": "first-seen", "changes": []})
        for path in ("plan", "changes", f"revisions/{UNKNOWN}/sections/goal"):
            self.assertRefused(self.ask("GET", f"/api/nebulas/{self.project}/gone/{path}"), 404, "not-found")

    def test_l2_each_replaced_sentence_is_a_removed_and_an_added_line(self):
        first, second = self.revise(1), self.revise(2)
        got = self.changes()
        self.assertEqual((got["from"], got["to"], got["basis"]), (first, second, "first-seen"))
        self.assertEqual(self.changed(), REPLACED)
        self.assertEqual({(c["kind"], c["path"]) for c in got["changes"]}, {
            ("changed", "Constraints"), ("changed", "Phase 2: Limit the attempts of one upload › Done when"),
            ("changed", "Phase 2: Limit the attempts of one upload › Checks")})
        self.assertIn({"op": " ", "text": "- Use only `sh` and the usual text tools."}, got["changes"][0]["lines"])

    def test_l2_sections_that_come_and_go(self):
        self.look()
        self.edit("nebula.md", "## Constraints", "## Limits")
        (self.neb.dir / "phases" / "03-recovery.md").unlink()
        self.look()
        got = [(c["section"], c["kind"]) for c in self.changes()["changes"]]
        gone = [f"phase-recovery-{part}" for part in ("goal", "done-when", "out-of-scope", "context", "contracts", "checks",
                                                      "proof-commands")]
        self.assertEqual(got[:4], [("overview", "changed"), ("constraints", "removed"), ("limits", "added"),
                                   (revisions.FACTS, "changed")])
        self.assertEqual(got[4:], [(sid, "removed") for sid in gone])

    def test_l2_only_spacing_or_comments_is_no_change(self):
        first = self.look()
        self.edit("nebula.md", "## Constraints\n", "## Constraints  \n\n\n")
        self.edit("nebula.md", "pr: none", "pr: none   # stay local")
        self.edit("nebula.md", "4xx response.\n", "4xx response.  \n\n")
        second = self.look()
        got = self.changes()
        self.assertNotEqual(first, second)
        self.assertEqual((got["from"], got["to"], got["changes"]), (first, second, []))

    def test_l3_a_run_is_no_change(self):
        self.edit("phases/01-classify.md", "## Out of scope", "## Review\nRead the script twice.\n\n## Out of scope")
        self.look()
        self.record_run()
        self.edit("nebula.md", "so there is one place", "so there is only one place")
        page = review_doc.nebula_page(self.neb)
        self.assertEqual([s["id"] for s in page["sections"] if not s.get("spec", True)],
                         ["needs-you", "phase-classify-review", "phase-classify-judge", "phase-classify-proof"])
        self.assertIn("phase-classify-review-2", [s["id"] for s in page["sections"]])   # the spec's own
        self.look()
        self.assertEqual(list(self.changed()), ["decisions"])
        plan = self.get_json(f"{self.api}/plan")
        (own,) = [s for s in plan["sections"] if s["id"].startswith("phase-classify-review")]
        self.assertEqual((own["id"], own["html"]), ("phase-classify-review", "<p>Read the script twice.</p>"))
        for words in ("it stops", "Two attempts so far", "judge unavailable"):
            self.assertNotIn(words, json.dumps(plan))

    def test_l3_the_existing_page_does_not_change(self):
        self.record_run()
        page = review_doc.nebula_page(self.neb)
        bare = {**page, "sections": [{k: v for k, v in s.items() if k not in ("spec", "stem")} for s in page["sections"]]}
        self.assertEqual(view.build_doc(lambda n: page, []), view.build_doc(lambda n: bare, []))

    def test_l3_ids_stay_apart_from_the_phases(self):
        self.edit("phases/03-recovery.md", "id: recovery", "id: facts")
        self.edit("nebula.md", "## Decisions", "## Phase facts\nA heading.\n\n## Phase classify\nAnother.\n\n## Decisions")
        ids = [s["id"] for s in self.get_json(f"{self.api}/plan")["sections"]]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertLessEqual({"phase-facts", "phase-facts-2", "phase-classify", "phase-classify-2", revisions.FACTS}, set(ids))

    def test_l3_dependencies_landing_and_base_are_changes(self):
        for name, old, new, words in (
                ("phases/03-recovery.md", "depends_on: [backoff]", "depends_on: [classify]", "depends on `classify`"),
                ("phases/03-recovery.md", "title:", "lands: false\ntitle:", "does not land"),
                ("nebula.md", "pr: none", "pr: none\nbase: develop", "Base: `develop`")):
            with self.subTest(new=new):
                self.post("/reviewed", {"revision": self.look()})
                self.edit(name, old, new)
                self.look()
                changed = self.changed()
                self.assertEqual(list(changed), [revisions.FACTS])
                self.assertIn(words, changed[revisions.FACTS][1][0])

    def test_l4_a_half_written_file_is_never_stored(self):
        first = self.look()
        whole = (self.neb.dir / "nebula.md").read_text()
        for name, text in (("nebula.md", ""), ("nebula.md", whole[:20]), ("phases/02-backoff.md", "---\nid: back"),
                           ("phases/02-backoff.md", b"---\nid: \xff")):
            with self.subTest(name=name, text=text):
                before = (self.neb.dir / name).read_bytes()
                self.put(name, text)
                self.kept.look()
                self.assertEqual(self.changes()["to"], first)
                self.assertEqual(self.index()["order"], [first])
                self.put(name, before)
        # A file that is written all the time isn't settled, on a server's first look either.
        shutil.rmtree(self.home)
        for snapshots in (self.snapshots, state.Snapshots()):
            stopping = threading.Event()

            def write():
                n = 0
                while not stopping.is_set():
                    n += 1
                    (self.neb.dir / "nebula.md").write_text(whole + "x" * n)
                    time.sleep(0.02)
            writing = threading.Thread(target=write)
            writing.start()
            try:
                revisions.Revisions(snapshots).look()
            finally:
                stopping.set()
                writing.join()
            self.assertEqual(list(self.home.glob("*.json")), [])

    def test_l4_an_edit_without_a_browser_is_kept(self):
        self.assertEqual(revisions.EVERY, 2)
        stopping = threading.Event()
        with mock.patch.object(revisions, "EVERY", 0.02):
            watching = threading.Thread(target=self.kept.watch, args=(stopping,), daemon=True)
            watching.start()
            seen = []
            for revision in (1, 2):
                self.write(revision)
                seen.append(self.neb.fingerprint())
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    if (self.home / "index.json").exists() and self.index()["order"] == seen:
                        break
                    time.sleep(0.05)
            stopping.set()
            watching.join(timeout=10)
        self.assertFalse(watching.is_alive())
        self.assertEqual(self.index()["order"], seen)
        self.assertEqual(self.changed(f"?from={seen[0]}"), REPLACED)
        for path in (self.home, *self.home.parents):
            if path == store.studio_home().parent:
                break
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)
        self.assertEqual({stat.S_IMODE(p.stat().st_mode) for p in self.home.iterdir()}, {0o600})

    def test_l4_one_nebula_that_fails_keeps_no_other_waiting(self):
        studio_world.nebula(self.repo, "aaa", "First", {"a": "pending"})
        real, logged, stopping = self.snapshots.spec, [], threading.Event()

        def spec(project, nebula):
            if nebula == "aaa":
                raise TypeError("nobody expected this")
            return real(project, nebula)
        with mock.patch.object(self.snapshots, "spec", spec), mock.patch.object(revisions, "EVERY", 0.01):
            watching = threading.Thread(target=self.kept.watch, args=(stopping, logged.append), daemon=True)
            watching.start()
            deadline = time.monotonic() + 20
            while len(logged) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(watching.is_alive())
            stopping.set()
            watching.join(timeout=10)
        self.assertEqual(set(logged), {"Revisions.look failed: TypeError"})
        self.assertEqual(self.index()["order"], [self.neb.fingerprint()])

    def test_l5_what_changes_are_compared_with(self):
        first = self.look()
        self.assertEqual(self.changes(), {"from": first, "to": first, "basis": "first-seen", "changes": []})
        second = self.revise(2)
        self.assertEqual(self.changes()["from"], first)
        self.assertEqual(self.post("/reviewed", {"revision": second}), {"reviewed": second})
        self.assertEqual(self.changes(), {"from": second, "to": second, "basis": "reviewed", "changes": []})
        self.assertEqual(self.changes(f"?from={first}")["basis"], "asked")
        self.assertEqual(self.changed(f"?from={first}"), REPLACED)
        for unknown in (UNKNOWN, "", "../../../config", "index"):
            self.assertRefused(self.ask("GET", f"{self.api}/changes?from={unknown}"), 404, "not-found")
            self.post("/reviewed", {"revision": unknown}, 404)
        self.post("/reviewed", {}, 404)

    def test_l5_back_to_the_reviewed_version_is_no_change(self):
        first = self.look()
        self.post("/reviewed", {"revision": first})
        second = self.revise(2)
        self.assertEqual(len(self.changes()["changes"]), 3)
        self.assertEqual(self.revise(1), first)
        self.assertEqual(self.changes(), {"from": first, "to": first, "basis": "reviewed", "changes": []})
        self.assertEqual(self.index()["order"], [second, first])   # the newest again, not a copy

    def test_l5_the_current_version_is_stored_by_the_route_that_names_it(self):
        self.assertFalse(self.home.exists())
        revision = self.neb.fingerprint()
        self.assertEqual(self.post("/reviewed", {"revision": revision}), {"reviewed": revision})
        self.assertEqual(self.index()["order"], [revision])

    def test_l5_the_versions_that_matter_survive_sixty_newer_ones(self):
        def newer(count, start):
            text = (self.neb.dir / "nebula.md").read_text()
            for n in range(start, start + count):
                self.put("nebula.md", f"{text}- 2026-12-02: Decision {n}.\n")
                self.kept.look()
            self.put("nebula.md", text)
        first = self.look()
        newer(60, 0)
        self.kept.look()
        order = self.index()["order"]
        self.assertEqual((len(order), order[-1], self.changes()["from"]), (50, first, first))
        self.edit("nebula.md", "one place", "a single place")
        named = self.look()
        self.comment(revision=named)
        self.edit("nebula.md", "a single place", "exactly one place")
        reviewed = self.look()
        self.post("/reviewed", {"revision": reviewed})
        self.edit("nebula.md", "exactly one place", "one spot")
        newer(60, 100)
        order = self.index()["order"]
        self.assertEqual((len(order), order[:2]), (52, [named, reviewed]))
        self.assertEqual({p.stem for p in self.home.glob("*.json")}, {*order, "index"})
        self.assertEqual(self.changes()["from"], reviewed)
        self.assertIn("a single place", self.get_json(f"{self.api}/revisions/{named}/sections/decisions")["html"])
        self.assertRefused(self.ask("GET", f"{self.api}/changes?from={first}"), 404, "not-found")

    def test_l5_nothing_is_dropped_while_the_comments_cannot_be_read(self):
        with mock.patch.object(revisions, "KEPT", 1):
            self.look()
            self.put("comments.json", "{")
            self.revise(2)
            self.edit("nebula.md", "one place", "a single place")
            self.look()
            self.assertEqual(len(self.index()["order"]), 3)

    def test_l5_a_project_that_reuses_an_id_begins_anew(self):
        self.look()
        other = self.repo.parent / "elsewhere" / self.repo.name
        other.parent.mkdir()
        shutil.copytree(self.repo, other, symlinks=True)
        config.remove_project(self.project)
        self.assertEqual(config.add_project(other)["id"], self.project)
        studio_world.nebula(other, NAME, "Another plan", {"a": "pending"})
        got = self.changes()
        self.assertEqual((got["from"], got["changes"]), (got["to"], []))

    def test_l5_damaged_records_are_reported_and_a_lost_one_is_not_missed(self):
        first, second = self.look(), self.revise(2)
        for text in ("{", "[]", '{"order": [1]}', '{"order": 1}'):
            whole = (self.home / "index.json").read_text()
            (self.home / "index.json").write_text(text)
            self.assertRefused(self.ask("GET", f"{self.api}/plan"), 503, "unavailable")
            (self.home / "index.json").write_text(whole)
        (self.home / f"{first}.json").write_text("{")
        self.assertRefused(self.ask("GET", f"{self.api}/changes"), 503, "unavailable")
        (self.home / f"{first}.json").unlink()
        self.assertEqual(self.changes(), {"from": second, "to": second, "basis": "first-seen", "changes": []})


class CommentTests(PlanCase, test_studio_server.ServerCase):
    def test_l6_a_comment_keeps_section_quote_and_revision(self):
        revision = self.neb.fingerprint()
        made = self.comment(quote="Make three retries after a failed upload.")
        self.assertEqual(self.stored(), [made])
        self.assertEqual({k: made[k] for k in ("id", "quote", "section", "section_id", "revision", "resolved")}, {
            "id": "c1", "quote": "Make three retries after a failed upload.", "section": "Constraints",
            "section_id": "constraints", "revision": revision, "resolved": False})
        self.revise(2)
        self.assertEqual(self.get_json(self.api)["comments"][0]["revision"], revision)
        was = self.get_json(f"{self.api}/revisions/{revision}/sections/constraints")
        self.assertEqual((was["title"], "Make three retries" in was["html"]), ("Constraints", True))
        self.assertIn("Why three?", self.run_cli("comments", NAME)[1])

    def test_l6_the_existing_functions_store_no_revision(self):
        self.assertNotIn("revision", view.add_comment(self.neb, "By hand", "", "Goal", section_id="goal"))
        self.assertEqual(sorted(self.stored()[0]), ["id", "quote", "resolved", "section", "section_id", "thread"])

    def test_l6_only_a_revisions_sections_can_be_commented_on(self):
        self.record_run()
        for fields in ({"section_id": "needs-you"}, {"section_id": "phase-classify-review"}, {"section_id": ""},
                       {"section_id": None}, {"revision": UNKNOWN}, {"revision": None}, {"revision": ["x"]}):
            with self.subTest(**fields):
                self.comment(status=404, **fields)
        self.comment(section_id=revisions.FACTS, section="Phase facts")
        self.assertEqual(len(self.stored()), 1)

    def test_l6_errors_say_what_kind_they_are(self):
        self.comment()
        self.post("/comments/c1/reply", {"request_id": "r", "body": "Because."})
        for path, body, status in (
                ("/comments/c9/reply", {"request_id": "a", "body": "x"}, 404), ("/comments/c9/resolve", {"resolved": True}, 404),
                ("/comments/c1/reply", {"request_id": "a", "body": " "}, 400), ("/comments/c1/reply", {"request_id": "a"}, 400),
                ("/comments/c1/reply", {"request_id": "a", "body": "x" * 10_001}, 400), ("/comments/c1/reply", {"body": "x"}, 400),
                ("/comments/c1/reply", {"request_id": "../a", "body": "x"}, 400), ("/comments/c1/resolve", {"resolved": "no"}, 400)):
            with self.subTest(path=path, body=str(body)[:40]):
                self.post(path, body, status)
        self.comment(body="", request="q-2", status=400)
        self.comment(quote=7, request="q-2", status=400)
        self.assertEqual(self.post("/comments/send")["ids"], ["c1"])
        self.post("/comments/send", status=409)
        for text in ("{", '{"comments": [7]}', "[" * 200_000):
            self.put("comments.json", text)
            for path, body in (("/comments/send", {}), ("/comments/c1/resolve", {"resolved": True}),
                               ("/comments/c1/reply", {"request_id": "b", "body": "x"})):
                self.assertNotIn(str(self.neb.dir), self.post(path, body, 503)["error"])
            self.comment(request="q-3", status=503)

    def test_l6_two_clients_at_once_lose_nothing(self):
        self.comment("The first", "q-0")

        def work(n):
            self.comment(f"Comment {n}", f"q-{n}")
            self.post("/comments/c1/reply", {"request_id": f"r-{n}", "body": f"Reply {n}"})
            self.post("/comments/c1/resolve", {"resolved": n % 2 == 0})
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(work, range(1, 17)))
        stored = self.stored()
        self.assertEqual(len({c["id"] for c in stored}), 17)
        self.assertEqual({c["thread"][0]["body"] for c in stored}, {"The first", *(f"Comment {n}" for n in range(1, 17))})
        self.assertEqual({e["body"] for e in stored[0]["thread"][1:]}, {f"Reply {n}" for n in range(1, 17)})

    def test_l7_a_repeated_request_adds_nothing(self):
        first = self.comment()
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            again = list(pool.map(lambda _: self.comment(), range(6)))
        self.assertEqual(again, [first] * 6)
        reply = {"request_id": "q-1", "body": "And why not?"}   # another purpose, so another request
        replied = [self.post("/comments/c1/reply", reply) for _ in range(2)]
        self.assertEqual((replied[0], len(replied[1]["thread"])), (replied[1], 2))
        # A restarted server, for which the version commented on is no longer the current one.
        self.write(2)
        self.snapshots = state.Snapshots()
        self.server = self.serve()
        self.assertEqual(self.comment(revision=first["revision"])["id"], "c1")
        self.post("/comments/c1/reply", reply)
        self.assertEqual([len(c["thread"]) for c in self.stored()], [2])

    def test_l7_the_newest_request_ids_are_kept(self):
        path = store.studio_home() / "requests.json"
        self.comment()
        entry = json.loads(path.read_text())[0]
        store.write_json("requests.json", [{**entry, "id": f"old-{n}"} for n in range(500)])
        self.comment(request="q-2")
        ids = [k["id"] for k in json.loads(path.read_text())]
        self.assertEqual((len(ids), ids[0], ids[-1]), (500, "old-1", "q-2"))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for damage in ("{", "{}", "[1]"):
            path.write_text(damage)
            self.comment(request="q-3", status=503)
        self.assertEqual(len(self.stored()), 2)


class ApprovalTests(PlanCase, test_studio_server.ServerCase):
    def approve(self, revision=None, status=200):
        return self.post("/approve", {"revision": revision or self.neb.fingerprint()}, status)

    def approval(self):
        return self.neb.load_state().get("approval")

    def test_l8_an_approval_names_its_revision_and_counts_as_a_review(self):
        self.look()
        second = self.revise(2)
        got = self.approve()
        self.assertEqual((got["approval"], got["repeated"], got["approval"]["fingerprint"]), (self.approval(), False, second))
        self.assertEqual(self.changes(), {"from": second, "to": second, "basis": "reviewed", "changes": []})
        self.assertEqual(self.get_json(self.api)["stage"], "approved")

    def test_l8_a_changed_spec_is_refused(self):
        first = self.look()
        self.write(2)
        self.assertEqual(self.approve(first, 409)["code"], "conflict")
        self.assertEqual((self.approval(), self.index()["reviewed"]), (None, None))
        self.assertEqual(self.changed(f"?from={first}"), REPLACED)
        self.approve(UNKNOWN, 409)
        self.post("/approve", {}, 400)
        # It changes after Studio looked, just before the approval is recorded.
        real = revisions.Shelf.require_stored

        def edited(shelf, revision):
            real(shelf, revision)
            studio_fixture.write_revision(self.neb.dir, 1)
        with mock.patch.object(revisions.Shelf, "require_stored", edited):
            self.approve(self.neb.fingerprint(), 409)
        self.assertIsNone(self.approval())

    def test_l8_a_repeated_approval_keeps_the_first_time(self):
        with mock.patch.object(time, "strftime", side_effect=lambda *a, n=iter(range(10_000)): f"2026-12-01T10:{next(n):04d}Z"):
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                got = list(pool.map(lambda _: self.approve(), range(6)))
            got.append(self.approve())
        self.assertEqual(len({g["approval"]["at"] for g in got}), 1)
        self.assertEqual([g["repeated"] for g in got].count(False), 1)
        self.assertEqual(got[0]["approval"], self.approval())

    def test_l8_an_invalid_or_unreadable_spec_cannot_be_approved(self):
        self.edit("phases/02-backoff.md", "## Goal", "## Aim")
        self.assertIn("'## Goal'", self.approve(status=400)["error"])
        self.look()
        revision = self.neb.fingerprint()
        self.put("nebula.md", "---\ntitle: cut")
        self.approve(revision, 503)
        self.assertIsNone(self.approval())
        self.assertIsNone(self.index()["reviewed"])

    def test_l9_an_approval_starts_nothing(self):
        view.add_comment(self.neb, "An older one", "", "Goal")
        view.send_comments(self.neb)
        view.take_events(self.neb)
        self.approve()
        self.approve()
        self.assertEqual(view.take_events(self.neb), [])
        self.assertEqual([e["kind"] for e in json.loads((self.neb.dir / "events.json").read_text())["events"]], ["comments"])
        self.assertFalse((self.neb.dir / "ledger.jsonl").exists())
        self.assertEqual({p["status"] for p in self.neb.load_state()["phases"].values()}, {"pending"})

    def test_l10_markup_and_links_are_made_harmless(self):
        self.edit("nebula.md", "- Stop on every", "- <script>x</script> <img src=x onerror=y> [a](javascript:z) [b](data:z) "
                                                  "[c](https://example.com/?q=\"><b>) Stop on every")
        (html,) = [s["html"] for s in self.get_json(f"{self.api}/plan")["sections"] if s["id"] == "constraints"]
        self.assertNotRegex(html, r"<(script|img|b)\b|href=\"(javascript|data)")
        self.assertIn("&lt;script&gt;", html)
        kept = self.get_json(f"{self.api}/revisions/{self.neb.fingerprint()}/sections/constraints")
        self.assertEqual(kept["html"], html)


class LinkerLeftoverTests(unittest.TestCase):
    def test_an_empty_folder_without_a_birth_time_has_an_age(self):
        folder = types.SimpleNamespace(stat=lambda: types.SimpleNamespace(st_mtime=7.0), iterdir=lambda: iter(()))
        self.assertEqual(linker._made(folder), 7.0)

    def test_an_unexpected_error_does_not_end_the_watch(self):
        looks, logged, stopping = [], [], threading.Event()

        def everything():
            looks.append(1)
            if len(looks) == 3:
                stopping.set()
            raise KeyError("/work/orchestrator")
        watched = linker.Linker(None, types.SimpleNamespace(all=everything))
        with mock.patch.object(linker, "EVERY", 0.001):
            watched.watch(stopping, logged.append)
        self.assertEqual((len(looks), logged), (3, ["Linker.link_new failed: KeyError"]))


class DemoTests(unittest.TestCase):
    def test_the_demo_shows_the_whole_scenario(self):
        done = subprocess.run([sys.executable, str(ROOT / "tests" / "studio_plan_demo.py")], capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(": NO", done.stdout)
        self.assertNotIn(os.path.expanduser("~"), done.stdout)
        self.assertLess(len(done.stdout.splitlines()), 90)


if __name__ == "__main__":
    unittest.main()
