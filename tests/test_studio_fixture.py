"""Tests for Studio's shared fixture, its Rex samples and the boundaries in docs/studio.md."""

import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import studio_fixture  # noqa: E402
import test_quasar  # noqa: E402
from quasar_core import nebula_store  # noqa: E402
from quasar_core import review_doc  # noqa: E402
from quasar_core import view  # noqa: E402

FIXTURES = studio_fixture.FIXTURES
CHANGED = ["constraints", "phase-backoff-done-when", "phase-backoff-checks"]
OLD_WORDING = ("three retries", "every 4xx", "retried three times")
SAMPLE_KEYS = {
    "ls": ("sessions",),
    "session-inspect": ("session_id", "windows", "clients"),
    "whoami": ("host_id", "rex_version", "api_revision"),
    "hosts": ("home", "hosts", "warnings"),
    "hosts-check": ("hosts",),
    "client-ls": ("clients",),
    "session-create": ("session_id", "initial_windows"),
    "block-process": ("foreground",),
    "block-inspect": ("session_id",),
}
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
INVENTED_UUID = re.compile(r"00000000-0000-4000-8000-[0-9]{12}")
ABSOLUTE_PATH = re.compile(r"(?:^|(?<=[\s:=])|(?<=://))/(?!/)\S*")


class NebulaFixture(test_quasar.Fixture):
    def setUp(self):
        super().setUp()
        self.neb = nebula_store.Nebula("retry-policy", self.repo)
        self.neb.dir.mkdir(parents=True)

    def write(self, revision):
        studio_fixture.write_revision(self.neb.dir, revision)


class RevisionTests(NebulaFixture):
    def test_revisions_validate_and_differ(self):
        fingerprints = set()
        for revision in studio_fixture.REVISIONS:
            self.write(revision)
            _, phases, errors, warnings = self.neb.load_spec()
            self.assertEqual((errors, warnings), ([], []))
            self.assertEqual({pid: p["depends_on"] for pid, p in phases.items()},
                             {"classify": [], "backoff": ["classify"], "recovery": ["backoff"]})
            fingerprints.add(self.neb.fingerprint())
        self.assertEqual(len(fingerprints), 2)

    def test_exactly_three_sections_change(self):
        pages = []
        for revision in studio_fixture.REVISIONS:
            self.write(revision)
            pages.append(review_doc.nebula_page(self.neb))
        self.assertEqual(studio_fixture.section_changes(*pages),
                         {"added": [], "removed": [], "changed": CHANGED})

    def test_contract_sentences(self):
        sentences = {
            1: ("- Make three retries after a failed upload.\n- Stop on every 4xx response.\n",
                "## Done when\n- An upload is retried three times.\n", "-eq 4 "),
            2: ("- Make three total attempts, including the first.\n"
                "- Retry HTTP 429 using Retry-After. Stop on every other 4xx response.\n",
                "## Done when\n- An upload is attempted at most three times in total, the first "
                "attempt included, for every retried status.\n", "-eq 3 "),
        }
        for revision, (constraints, done_when, count) in sentences.items():
            self.write(revision)
            backoff = (self.neb.phases_dir / "02-backoff.md").read_text()
            self.assertIn(constraints, (self.neb.dir / "nebula.md").read_text())
            self.assertIn(done_when, backoff)
            phase = self.neb.load_spec()[1]["backoff"]
            self.assertEqual(phase["checks"], [
                f"test \"$(sh upload.sh 500 | grep -c '^attempt ')\" {count}"
                "# quasar-lint: allow short-pattern"])
            self.assertEqual(phase["proof"], ["sh upload.sh 500"])

    def test_revision_2_has_no_old_wording(self):
        self.write(1)
        self.write(2)
        for path in [self.neb.dir / "nebula.md", *self.neb.phase_files()]:
            text = " ".join(path.read_text().lower().split())
            for wording in OLD_WORDING:
                self.assertNotIn(wording, text, path.name)

    def test_write_revision_replaces_the_spec_only(self):
        self.write(1)
        extra = self.neb.phases_dir / "04-extra.md"
        extra.write_text("---\nid: extra\n---\n")
        kept = [self.neb.dir / "state.json", self.neb.dir / "comments.json",
                self.neb.phases_dir / "notes.txt"]
        for path in kept:
            path.write_text("{}\n")
        self.write(2)
        source = FIXTURES / "retry-policy" / "r2"
        self.assertEqual([p.name for p in self.neb.phase_files()],
                         sorted(p.name for p in (source / "phases").glob("*.md")))
        for path in [self.neb.dir / "nebula.md", *self.neb.phase_files()]:
            self.assertEqual(path.read_bytes(), (source / path.relative_to(self.neb.dir)).read_bytes())
        self.assertEqual([p.read_text() for p in kept], ["{}\n"] * 3)
        with self.assertRaises(ValueError):
            self.write(3)


class WorkProductTests(NebulaFixture):
    def shell(self, command):
        return subprocess.run(["sh", "-c", command], cwd=self.repo, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30)

    def install(self, fixture, name):
        shutil.copyfile(FIXTURES / fixture, self.repo / name)

    def commands(self, pid, kind):
        self.write(2)
        return self.neb.load_spec()[1][pid][kind]

    def assertChecks(self, pid, passes):
        for command in self.commands(pid, "checks"):
            self.assertEqual(self.shell(command).returncode == 0, passes, command)

    def attempts(self, status):
        run = self.shell(f"sh upload.sh {status}")
        self.assertEqual(run.returncode, 0, run.stderr)
        lines = run.stdout.splitlines()
        self.assertEqual(lines, [f"attempt {n} {status}" for n in range(1, len(lines) + 1)])
        return len(lines)

    def test_checks_fail_before_the_work_and_pass_after(self):
        for pid, fixture, name in (("classify", "classify.sh", "classify.sh"),
                                   ("backoff", "upload-fixed.sh", "upload.sh"),
                                   ("recovery", "recovery.md", "recovery.md")):
            self.assertChecks(pid, False)
            self.install(fixture, name)
            self.assertChecks(pid, True)
            for command in self.commands(pid, "proof"):
                run = self.shell(command)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertTrue(run.stdout.strip(), command)

    def test_the_defect_passes_the_check_and_attempts_429_four_times(self):
        self.install("upload-defect.sh", "upload.sh")
        self.assertChecks("backoff", True)
        self.assertEqual([self.attempts(s) for s in (500, 429)], [3, 4])

    def test_the_fix_attempts_429_three_times(self):
        self.install("upload-fixed.sh", "upload.sh")
        self.assertEqual([self.attempts(s) for s in (500, 429, 404)], [3, 3, 1])

    def test_classify_follows_revision_2(self):
        self.install("classify.sh", "classify.sh")
        self.assertEqual([self.shell(f"sh classify.sh {s}").stdout.strip() for s in (500, 429, 404)],
                         ["retry", "retry", "stop"])


class OwnerTests(NebulaFixture):
    """The two quasar rows docs/studio.md calls tested."""

    def test_approval_fingerprint(self):
        self.write(1)
        seen = self.neb.fingerprint()
        nebula_store.approve_nebula(self.neb, seen)
        self.assertEqual(nebula_store.approval_status(self.neb, self.neb.load_state()), "current")
        self.assertEqual(view.load_events(self.neb), [])
        self.write(2)
        self.assertEqual(nebula_store.approval_status(self.neb, self.neb.load_state()), "changed")
        with self.assertRaises(nebula_store.SpecChanged):
            nebula_store.approve_nebula(self.neb, seen)
        self.assertEqual(self.neb.load_state()["approval"]["fingerprint"], seen)

    def test_comments(self):
        self.write(1)
        comment = view.add_comment(self.neb, "Is the first try counted?", section="Constraints",
                                   section_id="constraints")
        view.add_reply(self.neb, comment["id"], "It is now.", author="agent")
        view.set_resolved(self.neb, comment["id"], True)
        self.write(2)
        stored, = view.load_comments(self.neb)
        self.assertEqual((stored["section_id"], stored["resolved"]), ("constraints", True))
        self.assertEqual([entry["author"] for entry in stored["thread"]], ["you", "agent"])


def strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


class SampleTests(unittest.TestCase):
    def sample(self, name):
        return json.loads((FIXTURES / "rex" / f"{name}.json").read_text())

    def test_samples_parse_with_the_keys_later_phases_read(self):
        self.assertEqual({p.stem for p in (FIXTURES / "rex").iterdir()}, set(SAMPLE_KEYS))
        for name, keys in SAMPLE_KEYS.items():
            self.assertLessEqual(set(keys), set(self.sample(name)), name)
        for session in self.sample("ls")["sessions"]:
            self.assertEqual(set(session), {"session_id", "label"})
        self.assertEqual(set(self.sample("hosts")["home"]),
                         {"label", "endpoint", "this_machine", "reached"})
        self.assertIn("app", [c["info"]["kind"] for c in self.sample("client-ls")["clients"]])
        self.assertIn("cwd", self.sample("block-process")["foreground"])
        blocks = [b for w in self.sample("session-inspect")["windows"]
                  for layer in w["layers"] for b in layer["blocks"]]
        self.assertTrue(blocks)
        for block in blocks:
            self.assertTrue(block["block_id"].startswith("block:"))

    def test_uuids_are_invented(self):
        found = []
        for path in FIXTURES.rglob("*"):
            if path.is_file():
                found += UUID.findall(path.read_text())
        self.assertTrue(found)
        self.assertEqual([u for u in found if not INVENTED_UUID.fullmatch(u)], [])

    def test_absolute_paths_are_invented(self):
        found = [p for name in SAMPLE_KEYS for text in strings(self.sample(name))
                 for p in ABSOLUTE_PATH.findall(text)]
        self.assertIn("/work/orchestrator", found)
        self.assertIn("/work/rex/rex.sock", found)
        self.assertEqual([p for p in found if not p.startswith("/work/")], [])


class ScriptTests(test_quasar.Fixture):
    """The script, with a PATH that holds only git and, in one test, a fake rex."""

    def setUp(self):
        super().setUp()
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir()
        self.program("git", f'exec "{shutil.which("git")}" "$@"')

    def program(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run_script(self):
        run = subprocess.run([sys.executable, str(ROOT / "tests" / "studio_fixture.py")],
                             cwd=self.repo, env={**os.environ, "PATH": str(self.bin)},
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertFalse(self.home.exists(), "the script must use its own QUASAR_HOME")
        self.assertNotIn(self.tmp.name, run.stdout)
        return run.stdout

    def test_with_a_fake_rex(self):
        log = Path(self.tmp.name) / "rex.log"
        self.program("rex", f'echo "$*" >> "{log}"\n'
                            """echo '{"rex_version": "9.8.7", "api_revision": 65}'""")
        out = self.run_script()
        self.assertIn("rex: 9.8.7, API revision 65\n", out)
        self.assertEqual(log.read_text(), "--autostart=false version --json\n")
        self.assertIn(f"  changed: {', '.join(CHANGED)}\n", out)
        self.assertEqual(out.count("validation: 0 errors, 0 warnings"), 2)
        self.assertEqual(len(set(re.findall(r"fingerprint: ([0-9a-f]{64})", out))), 2)

    def test_without_rex(self):
        self.assertIn("rex: not installed\n", self.run_script())


if __name__ == "__main__":
    unittest.main()
