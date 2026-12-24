"""Tests for Studio's projects and its live snapshots of nebulas.

Run: python3 tests/run.py test_studio_state"""

import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_fixture  # noqa: E402
import test_quasar  # noqa: E402
from quasar_core import core  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import review_doc  # noqa: E402
from quasar_core import scheduler  # noqa: E402
from quasar_core import view  # noqa: E402
from quasar_core.studio import StudioError  # noqa: E402
from quasar_core.studio import config  # noqa: E402
from quasar_core.studio import state  # noqa: E402
from quasar_core.studio import store  # noqa: E402

NAME = "retry-policy"
SHA = "a" * 40
PHASES = ("classify", "backoff", "recovery")
UTC = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"
BLANK = {"revision": None, "doc": None, "run": {}, "next": None, "errors": [], "comments": []}


def event(kind, phase, ts="2026-12-01T10:00:00Z", **fields):
    return {"ts": ts, "event": kind, "phase": phase, **fields}


def landed(phase, ts="2026-12-01T11:00:00Z", outcome="landed"):
    return event("land", phase, ts, sha=SHA, outcome=outcome)


class StudioFixture(test_quasar.Fixture):
    """A configured project holding the retry-policy nebula at revision 1, its files old
    enough to count as written."""

    def setUp(self):
        super().setUp()
        self.project = config.add_project(self.repo)["id"]
        self.neb = nebula_store.Nebula(NAME, self.repo)
        self.neb.dir.mkdir(parents=True)
        self.write(1)
        self.snapshots = state.Snapshots()

    def age(self, folder=None):
        """Make every file look modified a while ago, each time a little later."""
        self.clock = getattr(self, "clock", time.time() - 5000) + 1
        for path in (folder or self.neb.dir).rglob("*"):
            if path.is_file() and not path.is_symlink() and path.stat().st_mtime > time.time() - 1000:
                os.utime(path, (self.clock, self.clock))

    def write(self, revision):
        studio_fixture.write_revision(self.neb.dir, revision)
        self.age()

    def put(self, name, content):
        path = self.neb.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content if isinstance(content, str) else json.dumps(content))
        self.age()
        return path

    def edit(self, name, old, new):
        text = (self.neb.dir / name).read_text()
        self.assertIn(old, text)
        self.put(name, text.replace(old, new, 1))

    def record(self, statuses, events=None, **phase_fields):
        """Save phase statuses, and the ledger's events unless None."""
        saved = self.neb.load_state()
        saved["phases"] = {pid: {"status": status, **phase_fields.get(pid, {})}
                           for pid, status in statuses.items()}
        self.neb.save_state(saved)
        if events is not None:
            (self.neb.dir / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        self.age()

    def get(self, project=None, name=NAME):
        return self.snapshots.get(project or self.project, name)

    def row(self, name=NAME):
        return next(r for r in self.snapshots.list_nebulas(self.project) if r["nebula"] == name)

    def assertCode(self, code, call, *args):
        with self.assertRaises(StudioError) as caught:
            call(*args)
        self.assertEqual(caught.exception.code, code, caught.exception)
        return str(caught.exception)

    def reasons(self, snapshot):
        return {d["part"]: d["reason"] for d in snapshot["degraded"]}


class ConfigTests(test_quasar.Fixture):
    def assertInvalid(self, *args):
        with self.assertRaises(StudioError) as caught:
            config.add_project(*args)
        self.assertEqual(caught.exception.code, "invalid")

    def test_reading_creates_nothing_and_gives_defaults(self):
        self.assertEqual(config.load(), {"projects": [], "port": 47800, "origin": None})
        self.assertEqual(config.projects(), [])
        self.assertFalse(self.home.exists())

    def test_saved_privately_and_kept(self):
        config.save({**config.load(), "port": 5000})
        home = store.studio_home()
        self.assertEqual(home, self.home.resolve() / "studio")
        self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((home / "config.json").stat().st_mode), 0o600)
        added = config.add_project(self.repo)
        self.assertEqual({stat.S_IMODE(f.stat().st_mode) for f in home.iterdir()}, {0o600})
        self.assertEqual(config.load(), {"projects": [added], "port": 5000, "origin": None})

    def test_add_find_and_remove(self):
        added = config.add_project(self.repo, "My  Repo!")
        self.assertEqual(added, {"id": "my-repo", "label": "My  Repo!", "path": str(self.repo.resolve())})
        self.assertEqual(config.add_project(str(self.repo), "Other"), added)
        other = self.repo.parent / "deep" / "repo"
        shutil.copytree(self.repo, other, symlinks=True)
        second = config.add_project(other, "My repo")
        self.assertEqual(second["id"], "my-repo-2")
        self.assertEqual(config.project("my-repo-2"), second)
        config.remove_project("my-repo")
        self.assertEqual(config.projects(), [second])
        for call in (config.project, config.remove_project):
            with self.assertRaises(StudioError) as caught:
                call("my-repo")
            self.assertEqual(caught.exception.code, "not-found")

    def test_only_a_repository_root_is_accepted(self):
        (self.repo / "sub").mkdir()
        for path in (self.repo / "sub", self.repo.parent, self.repo / "missing", self.repo / ".git", "a\0b"):
            with self.subTest(path=str(path)):
                self.assertInvalid(path)
        for label in ("", "  ", "two\nlines", "x" * 101, 5):
            with self.subTest(label=label):
                self.assertInvalid(self.repo, label)
        self.assertEqual(config.projects(), [])

    def test_a_linked_worktree_is_stored_as_its_main_tree(self):
        linked = self.repo.parent / "linked"
        test_quasar.sh("git", "worktree", "add", "-q", str(linked), "-b", "side", cwd=self.repo)
        added = config.add_project(linked)
        self.assertEqual(added["path"], str(self.repo.resolve()))
        self.assertEqual(config.add_project(self.repo), added)

    def test_damaged_settings_are_reported_and_never_overwritten(self):
        config.save(config.load())
        path = store.studio_home() / "config.json"
        for text in ('{"projects": [', "[]", '{"projects": [{"id": 1}]}'):
            path.write_text(text)
            for call in (config.load, lambda: config.add_project(self.repo)):
                with self.assertRaises(StudioError) as caught:
                    call()
                self.assertEqual(caught.exception.code, "unavailable")
            self.assertEqual(path.read_text(), text)

    def test_projects_added_at_once_are_all_kept(self):
        repos = [self.repo.parent / f"r{n}" / "repo" for n in range(6)]
        for repo in repos:
            shutil.copytree(self.repo, repo, symlinks=True)
        threads = [threading.Thread(target=config.add_project, args=(repo,)) for repo in repos]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual({p["path"] for p in config.projects()}, {str(r.resolve()) for r in repos})
        self.assertEqual(len({p["id"] for p in config.projects()}), 6)


class FreshnessTests(StudioFixture):
    def test_p1_external_edit_gives_a_new_revision_and_seq(self):
        first = self.get()
        self.assertEqual(first["revision"], self.neb.fingerprint())
        self.write(2)
        second = self.get()
        self.assertEqual(second["revision"], self.neb.fingerprint())
        self.assertNotEqual(first["revision"], second["revision"])
        self.assertGreater(second["seq"], first["seq"])
        self.assertEqual(second["boot"], first["boot"])
        self.assertEqual(second["doc"]["fingerprint"], second["revision"])
        for key in ("captured_at", "updated_at"):
            self.assertRegex(second[key], UTC)

    def test_p1_unchanged_nebula_is_not_parsed_again(self):
        first = self.get()
        with mock.patch.object(nebula_store.Nebula, "load_spec", side_effect=AssertionError("parsed again")), \
                mock.patch.object(state, "_now", return_value="2030-01-01T00:00:00Z"):
            again = self.get()
            self.assertEqual(self.row()["title"], first["title"])
        self.assertEqual(again.pop("captured_at"), "2030-01-01T00:00:00Z")
        first.pop("captured_at")
        self.assertEqual(again, first)

    def test_p1_every_file_of_the_snapshot_is_covered(self):
        statuses = {"classify": "spec-defect", "backoff": "pending", "recovery": "pending"}
        self.record(statuses, [event("start", "classify"), event("set", "classify", status="spec-defect")],
                    classify={"defect_report": "defects/classify/001.md"})
        judged = {"kind": "judge", "sha": SHA, "error": "no answer"}
        steps = {
            "defects/classify/001.md": "The rule contradicts itself.",
            "comments.json": {"next": 2, "comments": [
                {"id": "c1", "resolved": False, "thread": [{"author": "you", "body": "Why?"}]}]},
            "reviews/classify.md": f"Verdict: pass at {SHA}\nCriteria:\n- [PASS] D1 it stops\n",
            "proofs/classify.md": f"Commit: `{SHA}`\n",
            "judgements/classify.jsonl": json.dumps(judged) + "\n",
            "ledger.jsonl": (self.neb.dir / "ledger.jsonl").read_text()
            + json.dumps(event("agent", "-", role="reviewer")) + "\n",
            "state.json": (self.neb.dir / "state.json").read_text().replace(
                '"status": "spec-defect"', '"note": "see the report", "status": "spec-defect"'),
        }
        before = self.get()
        for name, content in steps.items():
            for round_ in ("created", "changed"):
                with self.subTest(name=name, round=round_):
                    if round_ == "changed":   # same size, and the time put back
                        path = self.neb.dir / name
                        times = path.stat().st_atime_ns, path.stat().st_mtime_ns
                        path.write_bytes(path.read_bytes())
                        os.utime(path, ns=times)
                        self.assertFalse(next(iter(self.snapshots._entries.values())).files.current())
                        continue
                    self.put(name, content)
                    after = self.get()
                    self.assertGreater(after["seq"], before["seq"])
                    self.assertEqual(after["revision"], before["revision"])
                    self.assertEqual(after["degraded"], [])
                    before = after
        page = json.dumps(before["doc"])
        for shown in ("contradicts itself", "it stops", "judge unavailable", "phase-classify-proof"):
            self.assertIn(shown, page)
        self.assertEqual([c["id"] for c in before["comments"]], ["c1"])

    def test_p1_a_caller_cannot_change_what_the_next_one_gets(self):
        first = self.get()
        first["doc"]["sections"].clear()
        first["run"].clear()
        self.assertTrue(self.get()["doc"]["sections"])
        self.assertEqual(set(self.get()["run"]), set(PHASES))

    def test_p2_projects_with_the_same_nebula_name_stay_apart(self):
        other = self.repo.parent / "elsewhere" / "repo"   # the same folder name too
        shutil.copytree(self.repo, other, symlinks=True)
        second = config.add_project(other)["id"]
        self.assertNotEqual(second, self.project)
        twin = nebula_store.Nebula(NAME, other)
        twin.dir.mkdir(parents=True)
        studio_fixture.write_revision(twin.dir, 2)
        self.age(twin.dir)
        view.add_comment(twin, "Only here")
        mine, theirs = self.get(), self.get(second)
        self.assertEqual((mine["project"], theirs["project"]), (self.project, second))
        self.assertEqual(mine["revision"], self.neb.fingerprint())
        self.assertEqual(theirs["revision"], twin.fingerprint())
        self.assertNotEqual(mine["revision"], theirs["revision"])
        self.assertEqual((len(mine["comments"]), len(theirs["comments"])), (0, 1))
        self.edit("nebula.md", "title: Retry failed uploads", "title: Mine")
        self.assertEqual(self.get()["title"], "Mine")
        self.assertEqual(self.get(second)["seq"], theirs["seq"])

    def test_p2_an_id_given_again_to_another_repository_shares_nothing(self):
        self.get()
        other = self.repo.parent / "elsewhere" / "repo"
        shutil.copytree(self.repo, other, symlinks=True)
        config.remove_project(self.project)
        self.assertEqual(config.add_project(other)["id"], self.project)
        self.assertCode("not-found", self.get)

    def test_p4_an_edit_during_the_build_is_never_mislabelled(self):
        old = self.neb.fingerprint()
        real = review_doc.nebula_page

        def edited_meanwhile(neb, open_comments=0):
            self.write(2)
            return real(neb, open_comments)
        with mock.patch.object(review_doc, "nebula_page", edited_meanwhile):
            built = self.get()
        self.assertEqual((built["revision"], built["doc"]["fingerprint"]), (old, old))
        text = json.dumps(built["doc"])
        self.assertIn("three retries", text)
        after = self.get()
        self.assertEqual(after["revision"], self.neb.fingerprint())
        self.assertNotEqual(after["revision"], old)
        self.assertNotIn("three retries", json.dumps(after["doc"]))

    def test_p4_threads_only_ever_see_a_revision_with_its_own_text(self):
        labels = {}
        for revision in (2, 1):
            self.write(revision)
            labels[self.neb.fingerprint()] = "three retries" if revision == 1 else None
        stop, wrong = threading.Event(), []

        def look():
            last = 0
            while not stop.is_set():
                got = self.get()
                has_old = "three retries" in json.dumps(got["doc"])
                if got["revision"] in labels and has_old != bool(labels[got["revision"]]) or got["seq"] < last:
                    wrong.append(got["revision"])
                last = got["seq"]
        threads = [threading.Thread(target=look) for _ in range(4)]
        for t in threads:
            t.start()
        for n in range(6):
            self.write(1 + n % 2)
            time.sleep(0.03)
        stop.set()
        for t in threads:
            t.join()
        self.assertEqual(wrong, [])


class HalfWrittenTests(StudioFixture):
    def breakages(self):
        first = "phases/01-classify.md"
        return {
            "an empty nebula.md": (lambda: self.put("nebula.md", ""), "nebula.md is empty"),
            "an empty phase": (lambda: self.put(first, " \n"), f"{first} is empty"),
            "nebula.md without a closing ---": (lambda: self.put("nebula.md", "---\ntitle: Ret"),
                                                "no closing '---'"),
            "a phase without a closing ---": (lambda: self.put(first, "---\nid: classify\n"),
                                              f"{first} is cut off"),
            "a character cut in half": (lambda: self.put("nebula.md", "---\ntitle: é".encode()[:-1]),
                                        "nebula.md isn't valid UTF-8"),
            "half a state.json": (lambda: self.put("state.json", '{"phases": {'), "state.json isn't complete"),
            "a state.json of another shape": (lambda: self.put("state.json", '{"phases": {"classify": {}}}'),
                                              "doesn't hold a nebula's state"),
            "no nebula.md": (lambda: (self.neb.dir / "nebula.md").unlink(), "nebula.md is missing"),
        }

    def repair(self, revision):
        (self.neb.dir / "state.json").unlink(missing_ok=True)
        self.write(revision)

    def test_p3_the_last_good_snapshot_is_served_until_the_file_is_whole(self):
        for n, (what, (damage, reason)) in enumerate(self.breakages().items()):
            with self.subTest(what=what):
                self.repair(1 + n % 2)
                good = self.get()
                self.assertIsNone(good["stale"])
                damage()
                stale = self.get()
                self.assertIn(reason, stale["stale"]["reason"])
                self.assertRegex(stale["stale"]["since"], UTC)
                self.assertGreater(stale["seq"], good["seq"])
                for key in set(good) - {"stale", "seq"}:
                    self.assertEqual(stale[key], good[key], key)
                self.assertEqual(self.get(), stale)
                self.assertEqual(self.row()["stale"], stale["stale"])
                self.repair(2 - n % 2)
                whole = self.get()
                self.assertIsNone(whole["stale"])
                self.assertEqual(whole["revision"], self.neb.fingerprint())
                self.assertNotEqual(whole["revision"], good["revision"])

    def test_p3_without_an_earlier_snapshot_it_is_unreadable(self):
        for what, (damage, reason) in self.breakages().items():
            with self.subTest(what=what):
                self.repair(1)
                damage()
                self.snapshots = state.Snapshots()
                got = self.get()
                self.assertEqual((got["stage"], got["title"]), ("unreadable", NAME))
                self.assertIn(reason, got["stale"]["reason"])
                self.assertEqual({k: got[k] for k in BLANK}, BLANK)
                self.assertEqual(self.row()["stage"], "unreadable")
                self.repair(1)
                self.assertEqual((self.get()["stage"], self.get()["stale"]), ("draft", None))

    def test_p3_everything_gone_from_a_nebula_that_had_a_spec(self):
        good = self.get()
        shutil.rmtree(self.neb.dir / "phases")
        (self.neb.dir / "nebula.md").unlink()
        got = self.get()
        self.assertEqual((got["stale"]["reason"], got["revision"]), ("nebula.md is missing", good["revision"]))

    def test_p3_a_file_written_a_moment_ago_is_read_again_once_settled(self):
        good = self.get()
        path = self.neb.dir / "nebula.md"
        whole = path.read_text().replace("Retry failed", "Repeat failed")
        path.write_text("---\ntitle: Repeat failed uploads\n---\n## Go")   # cut off after its frontmatter
        writer = threading.Timer(0.05, path.write_text, [whole])
        writer.start()
        got = self.get()
        writer.join()
        self.assertEqual((got["title"], got["stale"], got["errors"]), ("Repeat failed uploads", None, []))
        self.assertGreater(got["seq"], good["seq"])

    def test_p3_a_spec_that_keeps_changing_is_waited_for_at_most_a_second(self):
        good, path = self.get(), self.neb.dir / "nebula.md"
        text, stop = path.read_text(), threading.Event()

        def keep_writing():
            n = 0
            while not stop.is_set():
                n += 1
                staged = self.neb.dir / ".staged"
                staged.write_text(f"{text}\n- 2026-12-02: Note {n}.\n")
                staged.replace(path)
                stop.wait(0.02)
        writer = threading.Thread(target=keep_writing)
        writer.start()
        try:
            time.sleep(0.1)
            began = time.monotonic()
            stale = self.get()
            self.assertLess(time.monotonic() - began, 3)   # one second of waiting, on a busy machine
            fresh = state.Snapshots().get(self.project, NAME)
        finally:
            stop.set()
            writer.join()
        self.assertIn("still being written", stale["stale"]["reason"])
        self.assertEqual(stale["revision"], good["revision"])
        self.assertEqual((fresh["stage"], fresh["stale"]), ("draft", None))
        self.assertIsNone(self.get()["stale"])

    def test_p3_old_files_are_not_waited_for(self):
        with mock.patch.object(time, "sleep", side_effect=AssertionError("waited")):
            self.assertEqual(self.get()["stage"], "draft")

    def test_a_spec_with_errors_is_a_normal_draft(self):
        self.edit("phases/02-backoff.md", "[classify]", "[nothing]")
        got = self.get()
        self.assertEqual((got["stage"], got["stale"]), ("draft", None))
        self.assertIn("unknown phase 'nothing'", " ".join(got["errors"]))
        self.assertEqual({r["action"] for r in got["run"].values()}, {None})


class ContainmentTests(StudioFixture):
    def setUp(self):
        super().setUp()
        self.outside = self.repo.parent / "outside"
        self.outside.mkdir()

    def test_p5_unknown_names(self):
        self.assertCode("not-found", self.get, "nope")
        self.assertCode("not-found", self.snapshots.list_nebulas, "nope")
        self.assertCode("not-found", self.get, None, "missing")
        for name in ("Upper", "../x", "", "a/b", "demo\n", None, *core.RESERVED):
            with self.subTest(name=name):
                self.assertCode("invalid", self.snapshots.get, self.project, name)

    def test_p5_a_folder_deleted_after_a_good_snapshot(self):
        seq = self.get()["seq"]
        shutil.rmtree(self.neb.dir)
        self.assertCode("not-found", self.get)
        self.assertEqual(self.snapshots.list_nebulas(self.project), [])
        self.neb.dir.mkdir()
        self.assertEqual(self.get()["stage"], "empty")
        self.assertGreater(self.get()["seq"], seq)

    def move_out(self, name):
        """Replace a file or folder of the nebula with a link to it outside the state folder."""
        path = self.neb.dir / name
        target = self.outside / path.name
        shutil.move(path, target)
        path.symlink_to(target)

    def test_p5_spec_and_state_outside_are_refused(self):
        self.record(dict.fromkeys(PHASES, "pending"))
        for name in ("nebula.md", "phases", "phases/01-classify.md", "state.json"):
            with self.subTest(name=name):
                kept = self.repo.parent / "kept"
                shutil.copytree(self.neb.dir, kept)
                self.get()
                self.move_out(name)
                message = self.assertCode("refused", self.get)
                self.assertIn("outside", message)
                self.assertEqual((self.row()["stage"], self.row()["stale"]["reason"]), ("unreadable", message))
                self.snapshots = state.Snapshots()
                self.assertCode("refused", self.get)
                shutil.rmtree(self.neb.dir)
                shutil.rmtree(self.outside)
                self.outside.mkdir()
                kept.rename(self.neb.dir)

    def test_p5_other_files_outside_cost_only_their_part(self):
        self.record({"classify": "spec-defect", "backoff": "pending", "recovery": "pending"},
                    [event("start", "classify"), event("set", "classify", status="spec-defect")],
                    classify={"defect_report": "defects/classify/001.md", "note": "The note stays."})
        whole = self.get()
        files = {"comments.json": "comments", "ledger.jsonl": "ledger", "reviews/classify.md": "reviews/classify",
                 "proofs/classify.md": "proofs/classify", "judgements/classify.jsonl": "judgements/classify",
                 "defects/classify/001.md": "defects/classify"}
        for name in files:
            if not (self.neb.dir / name).exists():
                self.put(name, "SECRET")
            self.move_out(name)
        opened = []
        real = os.open

        def spy(path, *args, **kwargs):
            opened.append(str(path))
            return real(path, *args, **kwargs)
        with mock.patch.object(os, "open", spy):
            got = self.get()
        self.assertEqual([p for p in opened if str(self.outside.resolve()) in p], [])
        self.assertEqual(set(self.reasons(got)), set(files.values()))
        self.assertTrue(all("outside" in reason for reason in self.reasons(got).values()))
        self.assertNotIn("SECRET", json.dumps(got))
        self.assertIn("The note stays.", json.dumps(got["doc"]))
        self.assertEqual([s["id"] for s in got["doc"]["sections"]], [s["id"] for s in whole["doc"]["sections"]])
        self.assertEqual(got["run"]["classify"]["action"], "fix-spec")

    def test_p5_a_defect_report_path_leading_out_is_not_followed(self):
        secret = self.outside / "secret.md"
        secret.write_text("SECRET")
        for report in (str(secret), "../../../outside/secret.md", 5, "a\0b", "defects/none.md", "phases"):
            with self.subTest(report=report):
                self.record({"classify": "spec-defect"}, classify={"defect_report": report, "note": "Kept."})
                got = self.get()
                self.assertEqual(list(self.reasons(got)), ["defects/classify"])
                self.assertNotIn("SECRET", json.dumps(got))
                self.assertIn("Kept.", json.dumps(got["doc"]))

    def test_p5_a_pipe_is_never_waited_on(self):
        (self.neb.dir / "reviews").mkdir()
        os.mkfifo(self.neb.dir / "reviews" / "classify.md")
        self.assertIn("not a regular file", self.reasons(self.get())["reviews/classify"])
        os.unlink(self.neb.dir / "nebula.md")
        os.mkfifo(self.neb.dir / "nebula.md")
        self.assertIn("not a regular file", self.get()["stale"]["reason"])

    def tree(self, *folders):
        return {str(p): (p.lstat().st_mtime_ns, p.lstat().st_size, p.lstat().st_mode)
                for folder in folders for p in [folder, *folder.rglob("*")]}

    def test_p6_reading_leaves_no_trace(self):
        self.record({"classify": "passed"}, [event("start", "classify"), landed("classify")])
        self.put("comments.json", {"next": 1, "comments": []})
        self.assertFalse((self.neb.dir / ".lock").exists())
        status = test_quasar.sh("git", "status", "--porcelain", cwd=self.repo)
        before = self.tree(self.home, self.repo)
        self.get()
        self.snapshots.list_nebulas(self.project)
        self.assertEqual(self.tree(self.home, self.repo), before)
        self.assertEqual(test_quasar.sh("git", "status", "--porcelain", cwd=self.repo), status)

    def test_p7_damaged_parts_cost_only_themselves(self):
        self.record({"classify": "spec-defect", "backoff": "pending", "recovery": "pending"},
                    [event("start", "classify"), event("set", "classify", status="spec-defect")],
                    classify={"defect_report": "defects/classify/001.md", "note": "The note stays."})
        ledger = self.neb.dir / "ledger.jsonl"
        good = {"kind": "judge", "sha": SHA, "error": "no answer"}
        self.put("ledger.jsonl", ledger.read_text() + '{"event": "rev\n[1]\n{"event": "land", "phase": []}\n\n')
        self.put("judgements/classify.jsonl", json.dumps(good) + '\n{"kind": "judge", "sha"\n')
        for name in ("reviews/classify.md", "proofs/classify.md", "defects/classify/001.md"):
            self.put(name, b"\xff\xfe broken")
        comment = {"id": "c1", "resolved": False, "thread": [{"author": "you", "body": "Why?"}]}
        self.put("comments.json", {"comments": [comment, {"id": "c2"}, 7]})
        got = self.get()
        reasons = self.reasons(got)
        self.assertEqual(set(reasons), {"ledger", "comments", "judgements/classify", "reviews/classify",
                                        "proofs/classify", "defects/classify"})
        self.assertEqual(reasons["ledger"], "3 lines couldn't be read")
        self.assertEqual(reasons["judgements/classify"], "1 line couldn't be read")
        self.assertEqual(reasons["comments"], "2 comments couldn't be read")
        self.assertIn("UTF-8", reasons["reviews/classify"])
        self.assertEqual(got["comments"], [comment])
        self.assertEqual((got["stage"], got["run"]["classify"]["action"]), ("needs-planner", "fix-spec"))
        page = json.dumps(got["doc"])
        self.assertIn("The note stays.", page)
        self.assertIn("judge unavailable", page)
        self.put("comments.json", '{"comments": [')
        got = self.get()
        self.assertEqual((got["comments"], self.reasons(got)["comments"]), ([], "comments.json is damaged"))
        self.assertIsNone(got["stale"])


class StageTests(StudioFixture):
    def assertStage(self, stage):
        got = self.get()
        self.assertEqual(got["stage"], stage, got["run"])
        self.assertEqual(self.row()["stage"], stage)
        return got

    def approve(self):
        nebula_store.approve_nebula(self.neb, self.neb.fingerprint())
        self.age()

    def test_p8_empty_draft_and_approved(self):
        self.assertStage("draft")
        self.approve()
        got = self.assertStage("approved")
        self.assertEqual(got["doc"]["approval"]["status"], "current")
        self.assertEqual(self.row()["approval"], got["doc"]["approval"])
        self.edit("nebula.md", "Make three", "Make two")
        self.assertStage("draft")
        self.assertEqual(self.row()["approval"]["status"], "changed")
        bare = self.neb.dir.parent / "bare"
        (bare / "phases").mkdir(parents=True)
        got = self.get(name="bare")
        self.assertEqual({k: got[k] for k in ("stage", "title", "stale", *BLANK)},
                         {"stage": "empty", "title": "bare", "stale": None, **BLANK})
        self.assertEqual(self.get(name="bare")["seq"], got["seq"])

    def test_p8_a_run_with_a_ledger(self):
        self.record({"classify": "running", "backoff": "pending", "recovery": "pending"},
                    [event("start", "classify")], classify={"counts": {"checks": 2}, "note": "n"})
        got = self.assertStage("running")
        self.assertEqual(got["run"]["classify"], {
            "status": "running", "action": "wait", "blocked_by": [], "commit": None, "note": "n",
            "counts": {"checks": 2, "failed_reviews": 0, "rebases": 0, "spec_defects": 0}})
        self.assertEqual([got["run"][p]["action"] for p in PHASES], ["wait", "blocked", "blocked"])
        self.assertEqual(got["run"]["recovery"]["blocked_by"], ["backoff"])
        self.assertEqual(self.row()["phase_counts"], {"passed": 0, "running": 1, "spec-defect": 0, "pending": 2})
        self.assertIsNone(got["finished_at"])

    def test_p8_finished_with_and_without_the_final_review(self):
        events = [landed("classify"), landed("backoff", "2026-12-01T12:00:00Z"),
                  landed("recovery", "2026-12-01T13:00:00Z", "passed-no-land")]
        self.record(dict.fromkeys(PHASES, "passed"), events, classify={"commit": SHA})
        got = self.assertStage("finished")
        self.assertEqual((got["next"], got["finished_at"]), ("final-review", "2026-12-01T13:00:00Z"))
        self.assertEqual((got["run"]["classify"]["action"], got["run"]["classify"]["commit"]), ("done", SHA))
        self.record(dict.fromkeys(PHASES, "passed"), events + [event("review", "-", verdict="fail")])
        self.assertEqual(self.get()["next"], "final-review")
        self.record(dict.fromkeys(PHASES, "passed"), events + [event("review", "-", verdict="pass")])
        self.assertIsNone(self.assertStage("finished")["next"])

    def test_p8_a_defect_beside_a_running_phase(self):
        self.edit("phases/02-backoff.md", "[classify]", "[]")
        self.record({"classify": "running", "backoff": "spec-defect", "recovery": "pending"},
                    [event("start", "classify"), event("start", "backoff"),
                     event("set", "backoff", status="spec-defect")])
        got = self.assertStage("needs-planner")
        self.assertEqual([got["run"][p]["action"] for p in PHASES], ["wait", "fix-spec", "blocked"])

    def test_p8_the_review_cap(self):
        fails = [event("review", "classify", sha=SHA, verdict="fail", round=n) for n in range(1, 6)]
        self.record({"classify": "running"}, [event("start", "classify"), *fails])
        self.assertEqual(self.assertStage("needs-planner")["run"]["classify"]["action"], "review-cap")

    def test_p8_a_validation_error_during_a_run(self):
        self.record({"classify": "running", "backoff": "pending", "recovery": "pending"},
                    [event("start", "classify")])
        self.edit("phases/03-recovery.md", "[backoff]", "[nothing]")
        got = self.assertStage("running")
        self.assertEqual((got["run"]["classify"]["status"], got["run"]["classify"]["action"]), ("running", None))
        self.assertTrue(got["errors"])

    def test_p8_a_phase_that_does_not_parse_keeps_its_recorded_status(self):
        self.record({"classify": "passed", "backoff": "passed", "recovery": "spec-defect"},
                    [event("start", "classify")])
        self.edit("phases/03-recovery.md", "id: recovery", "id: recovery\nnot a field")
        got = self.assertStage("needs-planner")
        self.assertEqual(set(got["run"]), {"classify", "backoff"})
        self.assertEqual(self.row()["phase_counts"]["spec-defect"], 1)
        self.record({"classify": "passed", "backoff": "passed"}, [event("start", "classify")])
        self.assertIsNone(self.assertStage("running")["next"])

    def test_p8_a_phase_set_back_to_pending(self):
        self.record(dict.fromkeys(PHASES, "pending"),
                    [event("start", "classify"), event("set", "classify", status="pending")])
        self.assertEqual(self.assertStage("running")["run"]["classify"]["action"], "start")

    def test_p8_a_phase_added_after_all_passed(self):
        self.record(dict.fromkeys(PHASES, "passed"),
                    [e for p in PHASES for e in (event("start", p), landed(p))])
        self.assertStage("finished")
        self.put("phases/04-more.md", test_quasar.phase("more"))
        got = self.assertStage("running")
        self.assertEqual((got["run"]["more"]["action"], got["next"]), ("start", None))

    def test_p8_decisions_edited_during_a_run(self):
        self.approve()
        self.record({"classify": "running"}, [event("start", "classify")])
        self.edit("nebula.md", "## Decisions\n", "## Decisions\n- 2026-12-02: One more.\n")
        got = self.assertStage("running")
        self.assertEqual(got["doc"]["approval"]["status"], "changed")

    def test_p8_an_older_nebula_without_a_ledger(self):
        self.record({"classify": "passed", "backoff": "pending", "recovery": "pending"})
        got = self.assertStage("running")
        self.assertEqual([got["run"][p]["action"] for p in PHASES], ["done", "start", "blocked"])
        self.assertEqual(got["run"]["recovery"]["blocked_by"], ["backoff"])
        self.record({"classify": "passed", "backoff": "running", "recovery": "pending"})
        self.assertEqual(self.assertStage("running")["run"]["backoff"]["action"], "wait")
        self.record({"classify": "passed", "backoff": "spec-defect", "recovery": "pending"})
        self.assertEqual(self.assertStage("needs-planner")["run"]["backoff"]["action"], "fix-spec")
        self.record(dict.fromkeys(PHASES, "passed"))
        self.assertIsNone(self.assertStage("finished")["finished_at"])

    def test_p8_a_lasting_disagreement_is_reported(self):
        self.record({"classify": "running"}, [event("start", "classify"), landed("classify")])
        self.assertEqual(self.assertStage("needs-planner")["run"]["classify"]["action"], "check-state")

    def test_p8_a_read_between_state_and_ledger_is_not_a_disagreement(self):
        self.record({"classify": "passed"}, [event("start", "classify")])
        real, waits = time.sleep, []

        def ledger_catches_up(seconds):
            waits.append(seconds)
            self.record({"classify": "passed"}, [event("start", "classify"), landed("classify")])
            real(0)
        with mock.patch.object(time, "sleep", ledger_catches_up):
            got = self.get()
        self.assertEqual((got["stage"], got["run"]["classify"]["action"]), ("running", "done"))
        self.assertEqual(waits, [state.RECHECK])
        self.assertGreaterEqual(state.RECHECK, 0.2)

    def test_p8_disagreements_that_never_last_are_not_reported(self):
        turns = iter([{"classify"}, {"backoff"}] * 10)

        def alternate(actions, statuses, name="<name>"):
            disputed = next(turns)
            return [{**a, "action": "check-state"} if a["phase"] in disputed else a for a in actions]
        self.record(dict.fromkeys(PHASES, "pending"), [])
        with mock.patch.object(time, "sleep"), mock.patch.object(scheduler, "with_state", alternate):
            got = self.get()
        self.assertEqual([got["run"][p]["action"] for p in PHASES], ["start", "blocked", "blocked"])
        self.assertEqual(got["run"]["backoff"]["blocked_by"], ["classify"])

    def test_the_recorded_runtime_counts_not_the_environment(self):
        self.record({"classify": "running"}, [event("start", "classify")])
        with mock.patch.dict(os.environ, QUASAR_CODER_RUNTIME="sbx"):
            self.assertStage("running")


class ListTests(StudioFixture):
    def other(self, name, revision=2):
        folder = self.neb.dir.parent / name
        folder.mkdir()
        studio_fixture.write_revision(folder, revision)
        self.age(folder)
        return folder

    def test_newest_first_with_every_field(self):
        self.other("later")
        rows = self.snapshots.list_nebulas(self.project)
        self.assertEqual([r["nebula"] for r in rows], ["later", NAME])
        self.assertEqual(rows[1], {
            "project": self.project, "nebula": NAME, "title": "Retry failed uploads", "stage": "draft",
            "phase_counts": {"passed": 0, "running": 0, "spec-defect": 0, "pending": 3},
            "approval": {"status": "none", "at": None}, "updated_at": self.get()["updated_at"], "stale": None})

    def test_p9_odd_folders_are_left_out_and_a_broken_one_is_shown(self):
        broken = self.other("broken")
        (broken / "nebula.md").write_bytes(b"")
        self.age(broken)
        refused = self.other("refused")
        (refused / "nebula.md").unlink()
        (refused / "nebula.md").symlink_to(self.repo / "README.md")
        for name in ("Bad_Name", *core.RESERVED):
            self.other(name)
        (self.neb.dir.parent / "linked").symlink_to(self.neb.dir)
        rows = {r["nebula"]: r["stage"] for r in self.snapshots.list_nebulas(self.project)}
        self.assertEqual(rows, {NAME: "draft", "broken": "unreadable", "refused": "unreadable"})
        self.assertCode("refused", self.get, None, "linked")

    def test_p9_a_project_without_its_repository_is_unavailable(self):
        self.get()
        self.repo.rename(self.repo.parent / "moved")
        try:
            self.assertCode("unavailable", self.get)
            self.assertCode("unavailable", self.snapshots.list_nebulas, self.project)
        finally:
            (self.repo.parent / "moved").rename(self.repo)
        self.assertEqual(self.get()["stage"], "draft")

    def test_a_project_without_nebulas_has_an_empty_list(self):
        shutil.rmtree(self.neb.dir.parent)
        self.assertEqual(self.snapshots.list_nebulas(self.project), [])


class DemoTests(unittest.TestCase):
    def test_demo_prints_no_local_path(self):
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "studio_state_demo.py")],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        for part in ("revision 1", "revision 2", "stale", "recovered", "not-found"):
            self.assertIn(part, run.stdout)
        self.assertNotRegex(run.stdout, r"(?m)(^|[\s'\"=(])/\w")


if __name__ == "__main__":
    unittest.main()
