"""Tests for `quasar.py audit` (scripts/quasar_core/audit.py). Run: python3 -m unittest discover tests"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from test_quasar import Fixture, phase, sh  # noqa: E402

from quasar_core import audit  # noqa: E402
from quasar_core import core  # noqa: E402
from quasar_core import gitops  # noqa: E402
from quasar_core import nebula_store  # noqa: E402


def finding(title="Crash on empty input", severity="bug", location="app.py:3", **extra):
    return {"title": title, "location": location, "severity": severity,
            "what": f"{title}: what happens", "reproduce": "python3 app.py ''", **extra}


def result(issue, outcome="confirmed", kind="behaviour", **extra):
    return {"issue": issue, "kind": kind, "outcome": outcome,
            "files": [{"path": "repro.sh", "content": "python3 app.py ''\n"}],
            "command": "sh repro.sh", "output": "Traceback ...\nIndexError",
            "explanation": "The empty string is indexed.", **extra}


class AuditFixture(Fixture):
    def setUp(self):
        super().setUp()
        (self.repo / "app.py").write_text("import sys\nword = sys.argv[1]\nprint(word[0])\n")
        sh("git", "add", ".", cwd=self.repo)
        sh("git", "commit", "-qm", "app", cwd=self.repo)
        self.head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True,
                                   text=True, check=True).stdout.strip()
        self.files = Path(self.tmp.name) / "files"
        self.files.mkdir()
        self.written = 0

    def ok(self, *argv):
        code, out = self.run_cli(*argv)
        self.assertEqual(code, 0, out)
        return out

    def refused(self, *argv):
        code, out = self.run_cli(*argv)
        self.assertEqual(code, 1, out)
        return out

    def start_audit(self, *argv):
        return json.loads(self.ok("audit", "start", *argv))

    def file(self, data) -> str:
        self.written += 1
        path = self.files / f"{self.written}.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        return str(path)

    def record(self, audit_id, kind, data):
        return self.ok("audit", "record", audit_id, kind, self.file(data))

    def refuse_record(self, audit_id, kind, data):
        return self.refused("audit", "record", audit_id, kind, self.file(data))

    def stored(self, info) -> str:
        """Every stored record of the audit, as one text."""
        d = Path(info["dir"])
        return "\n".join(p.read_text() for p in sorted(d.rglob("*.json")) if "checkouts" not in p.parts)

    def three_reviewers(self, audit_id):
        self.record(audit_id, "findings", {"reviewer": "general", "lens": "generalist", "findings": [
            finding(), finding("Unused import", "nit", "app.py:1")]})
        self.record(audit_id, "findings", {"reviewer": "edge-cases", "lens": "edge cases", "findings": [
            finding("Empty argument crashes"), finding("No argument crashes", location="app.py:2")]})
        self.record(audit_id, "findings", {"reviewer": "safety", "lens": "safety", "findings": [
            finding("Prints untrusted input", "risk", "app.py:3")]})
        return self.record(audit_id, "issues", {"issues": [
            {"finding_ids": ["general-1", "edge-cases-1"], "title": "Crash on an empty argument",
             "location": "app.py:3", "description": "word[0] on ''", "severity": "bug"},
            {"finding_ids": ["edge-cases-2"], "title": "Crash with no argument",
             "location": "app.py:2", "description": "sys.argv[1] missing", "severity": "bug"},
            {"finding_ids": ["safety-1"], "title": "Prints untrusted input", "location": "app.py:3",
             "description": "terminal escapes pass through", "severity": "risk"},
            {"finding_ids": ["general-2"], "title": "Unused import", "location": "app.py:1",
             "description": "nothing", "severity": "nit"}]})


class AuditRecordsStartTests(AuditFixture):
    def test_audit_records_start_prints_and_stores_the_scope(self):
        info = self.start_audit()
        self.assertEqual(set(info), {"id", "dir", "sha", "range", "paths"})
        self.assertRegex(info["id"], r"^\d{8}-\d{6}$")
        key = nebula_store.repo_key(gitops.repo_root("."))
        self.assertEqual(Path(info["dir"]), nebula_store.quasar_home() / key / "audits" / info["id"])
        self.assertEqual((info["sha"], info["range"], info["paths"]), (self.head, None, []))
        self.assertEqual(json.loads((Path(info["dir"]) / "scope.json").read_text()),
                         {"sha": self.head, "range": None, "paths": []})

    def test_audit_records_start_takes_a_range_and_repository_relative_paths(self):
        first = subprocess.run(["git", "rev-list", "--max-parents=0", "HEAD"], cwd=self.repo,
                               capture_output=True, text=True, check=True).stdout.strip()
        (self.repo / "src").mkdir()
        os.chdir(self.repo / "src")
        info = self.start_audit("--range", f"{first}..main", ".", "../app.py", "../app.py")
        self.assertEqual((info["sha"], info["range"], info["paths"]),
                         (self.head, f"{first}..{self.head}", ["src", "app.py"]))
        self.assertEqual(self.start_audit("..", "src")["paths"], [])

    def test_audit_input_contract(self):
        end = self.commit_in(self.repo, "audited.txt")
        sh("git", "branch", "moving", end, cwd=self.repo)
        later = self.commit_in(self.repo, "later.txt")
        info = self.start_audit("--range", "HEAD~2..moving")
        scope = json.loads((Path(info["dir"]) / "scope.json").read_text())
        self.assertEqual(scope["range"], f"{self.head}..{end}")
        self.assertEqual(info["range"], scope["range"])
        checkout = Path(self.ok("audit", "checkout", info["id"], "review").strip())
        checked_out = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                             cwd=checkout, text=True, timeout=5)
        self.assertEqual(checked_out.strip(), end)
        branch = subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], cwd=checkout,
                                capture_output=True, timeout=5)
        self.assertEqual(branch.returncode, 1)

        def assert_diff(label):
            changed = subprocess.check_output(["git", "diff", "--name-only", info["range"]],
                                              cwd=checkout, text=True, timeout=5)
            self.assertEqual(changed.splitlines(), ["audited.txt"])
            print(f"Reviewer range {label}: {changed.strip()}")

        assert_diff("after detached checkout")
        sh("git", "branch", "-f", "moving", later, cwd=self.repo)
        assert_diff("after moving the audited branch")

        self.record(info["id"], "findings", {"reviewer": "general", "lens": "generalist",
                                             "findings": []})
        before = self.stored(info)
        fifo = self.files / "report.fifo"
        os.mkfifo(fifo)
        script = core.ENTRY_SCRIPT
        proc = subprocess.run([sys.executable, str(script), "audit", "record", info["id"],
                               "findings", str(fifo)], cwd=self.repo, capture_output=True,
                              text=True, timeout=5)
        self.assertEqual(proc.returncode, 1)
        rejection = proc.stderr.strip().replace(str(fifo), "<fifo>")
        self.assertEqual(rejection, "error: refusing the findings file <fifo>: it is not a regular file")
        self.assertEqual(self.stored(info), before)
        print(f"FIFO CLI rejection (exit {proc.returncode}): {rejection}")

    def test_audit_records_start_refuses_outside_paths_and_bad_ranges(self):
        self.assertIn("outside the repository", self.refused("audit", "start", "../elsewhere"))
        self.assertIn("can't resolve", self.refused("audit", "start", "--range", "main..nowhere"))
        self.assertIn("A..B", self.refused("audit", "start", "--range", "main"))
        self.assertFalse((nebula_store.quasar_home() / nebula_store.repo_key(self.repo) / "audits").exists()
                         and any((nebula_store.quasar_home() / nebula_store.repo_key(self.repo) / "audits").iterdir()))

    def test_audit_records_start_adds_a_suffix_when_the_id_is_taken(self):
        with mock.patch.object(audit.time, "strftime", return_value="20261202-120000"):
            ids = [self.start_audit()["id"] for _ in range(3)]
        self.assertEqual(ids, ["20261202-120000", "20261202-120000-2", "20261202-120000-3"])


class AuditRecordsCheckoutTests(AuditFixture):
    def test_audit_records_checkout_is_a_detached_worktree_of_the_audited_commit(self):
        info = self.start_audit()
        self.commit_in(self.repo, "later.txt")
        path = Path(self.ok("audit", "checkout", info["id"], "verify-1").strip())
        self.assertEqual(path, Path(info["dir"]) / "checkouts" / "verify-1")
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True,
                              check=True).stdout.strip()
        self.assertEqual(head, self.head)
        branch = subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], cwd=path, capture_output=True)
        self.assertNotEqual(branch.returncode, 0)
        self.assertIn("already used", self.refused("audit", "checkout", info["id"], "verify-1"))

    def test_audit_records_names_that_could_leave_the_audit_folder_are_refused(self):
        info = self.start_audit()
        for name in ("../x", "x/../../y", "_x", "X", ""):
            self.refused("audit", "checkout", info["id"], name)
            self.refuse_record(info["id"], "findings",
                               {"reviewer": name, "lens": "l", "findings": [finding()]})
        self.refused("audit", "report", "../" + info["id"])
        self.assertFalse((Path(info["dir"]) / "checkouts").exists())
        self.assertFalse((Path(info["dir"]) / "findings").exists())
        self.assertFalse((Path(info["dir"]).parent / "x").exists())

    def test_audit_records_clean_removes_checkouts_and_keeps_records(self):
        info = self.start_audit()
        self.three_reviewers(info["id"])
        for name in ("v1", "v2"):
            self.ok("audit", "checkout", info["id"], name)
        self.ok("audit", "report", info["id"])
        out = self.ok("audit", "clean", info["id"])
        self.assertIn("2 checkouts removed", out)
        listed = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=self.repo,
                                capture_output=True, text=True, check=True).stdout
        self.assertNotIn("audits", listed)
        self.assertEqual(listed.count("worktree "), 1)
        d = Path(info["dir"])
        self.assertFalse((d / "checkouts").exists())
        for kept in ("scope.json", "issues.json", "report.md", "findings/general.json"):
            self.assertTrue((d / kept).is_file(), kept)


class AuditRecordsRecordTests(AuditFixture):
    def setUp(self):
        super().setUp()
        self.info = self.start_audit()
        self.id = self.info["id"]
        self.dir = Path(self.info["dir"])

    def test_audit_records_findings_are_numbered_stored_and_replaced(self):
        out = self.record(self.id, "findings", {"reviewer": "general", "lens": "generalist",
                                                "findings": [finding(), finding("Second")]})
        self.assertEqual(out.split(), ["general-1", "general-2"])
        stored = json.loads((self.dir / "findings" / "general.json").read_text())
        self.assertEqual([f["id"] for f in stored["findings"]], ["general-1", "general-2"])
        self.assertEqual(stored["lens"], "generalist")
        self.record(self.id, "findings", {"reviewer": "general", "lens": "generalist",
                                          "findings": [finding("Only")]})
        stored = json.loads((self.dir / "findings" / "general.json").read_text())
        self.assertEqual([f["title"] for f in stored["findings"]], ["Only"])

    def test_audit_records_findings_refuse_any_shape_mismatch(self):
        good = {"reviewer": "general", "lens": "generalist", "findings": [finding()]}
        bad = {
            "missing 'lens'": {k: v for k, v in good.items() if k != "lens"},
            "unknown key 'extra'": {**good, "extra": 1},
            "findings[0] is missing 'what'": {**good, "findings": [
                {k: v for k, v in finding().items() if k != "what"}]},
            "findings[0] has unknown key 'id'": {**good, "findings": [finding(id="x-1")]},
            "findings[0].severity must be one of bug, risk, nit": {**good, "findings": [
                finding(severity="major")]},
            "findings[0].title must be a string": {**good, "findings": [finding(title=3)]},
            "findings must be a list": {**good, "findings": finding()},
        }
        for message, data in bad.items():
            self.assertIn(message, self.refuse_record(self.id, "findings", data))
        self.assertIn("not JSON", self.refuse_record(self.id, "findings", "{"))
        self.assertFalse((self.dir / "findings").exists())

    def test_audit_records_refuse_a_symlinked_file(self):
        real = self.file({"reviewer": "general", "lens": "generalist", "findings": [finding()]})
        link = self.files / "link.json"
        link.symlink_to(real)
        self.assertIn("symlink", self.refused("audit", "record", self.id, "findings", str(link)))
        self.assertFalse((self.dir / "findings").exists())

    def test_audit_records_issues_number_every_finding_into_exactly_one_issue(self):
        out = self.three_reviewers(self.id)
        self.assertEqual(out.splitlines(), ["I1 bug", "I2 bug", "I3 risk", "I4 nit"])
        issues = json.loads((self.dir / "issues.json").read_text())["issues"]
        self.assertEqual([i["id"] for i in issues], ["I1", "I2", "I3", "I4"])
        self.assertEqual(issues[0]["finding_ids"], ["general-1", "edge-cases-1"])

    def test_audit_records_issues_refuse_a_missing_repeated_or_unknown_finding(self):
        self.record(self.id, "findings", {"reviewer": "general", "lens": "generalist",
                                          "findings": [finding(), finding("Second")]})

        def issue(*ids, **extra):
            return {"finding_ids": list(ids), "title": "t", "location": "l", "description": "d",
                    "severity": "bug", **extra}
        out = self.refuse_record(self.id, "issues", {"issues": [issue("general-1")]})
        self.assertIn("findings in no issue: general-2", out)
        out = self.refuse_record(self.id, "issues", {"issues": [
            issue("general-1", "general-2"), issue("general-2")]})
        self.assertIn("general-2 is in issue 1 and issue 2", out)
        out = self.refuse_record(self.id, "issues", {"issues": [
            issue("general-1", "general-1", "general-2")]})
        self.assertIn("general-1 is in issue 1 and issue 1", out)
        out = self.refuse_record(self.id, "issues", {"issues": [issue("general-1", "general-2", "x-1")]})
        self.assertIn("unknown finding id 'x-1'", out)
        out = self.refuse_record(self.id, "issues", {"issues": [issue("general-1", "general-2", id="I9")]})
        self.assertIn("unknown key 'id'", out)
        out = self.refuse_record(self.id, "issues", {"issues": [issue("general-1", "general-2",
                                                                      severity="high")]})
        self.assertIn("severity must be one of", out)
        self.assertFalse((self.dir / "issues.json").exists())

    def test_audit_records_findings_are_frozen_once_issues_exist(self):
        self.three_reviewers(self.id)
        out = self.refuse_record(self.id, "findings", {"reviewer": "late", "lens": "l",
                                                       "findings": [finding()]})
        self.assertIn("issues are already recorded", out)
        self.assertFalse((self.dir / "findings" / "late.json").exists())

    def test_audit_records_verifications_replace_by_issue_and_freeze_issues(self):
        self.three_reviewers(self.id)
        out = self.record(self.id, "verifications", {"results": [
            result("I2", "unconfirmed"), result("I1", "refuted"), result("I1")]})
        self.assertEqual(out.splitlines(), ["I1 confirmed", "I2 unconfirmed"])
        self.record(self.id, "verifications", {"results": [result("I2", "refuted", "docs")]})
        stored = json.loads((self.dir / "verifications.json").read_text())["results"]
        self.assertEqual([(r["issue"], r["outcome"], r["kind"]) for r in stored],
                         [("I1", "confirmed", "behaviour"), ("I2", "refuted", "docs")])
        issues = json.loads((self.dir / "issues.json").read_text())
        out = self.refuse_record(self.id, "issues", issues | {"issues": [
            {k: v for k, v in i.items() if k != "id"} for i in issues["issues"]]})
        self.assertIn("verifications are already recorded", out)

    def test_audit_records_verifications_refuse_unknown_issues_and_bad_shapes(self):
        self.three_reviewers(self.id)
        self.assertIn("'I9' is not a recorded issue",
                      self.refuse_record(self.id, "verifications", {"results": [result("I1"), result("I9")]}))
        self.assertIn("kind must be one of behaviour, safety, docs, dead-code",
                      self.refuse_record(self.id, "verifications", {"results": [result("I1", kind="perf")]}))
        self.assertIn("outcome must be one of",
                      self.refuse_record(self.id, "verifications", {"results": [result("I1", "maybe")]}))
        self.assertIn("is missing 'explanation'", self.refuse_record(self.id, "verifications", {
            "results": [{k: v for k, v in result("I1").items() if k != "explanation"}]}))
        self.assertIn("files[0] has unknown key 'mode'", self.refuse_record(self.id, "verifications", {
            "results": [result("I1", files=[{"path": "a", "content": "b", "mode": "x"}])]}))
        self.assertFalse((self.dir / "verifications.json").exists())

    def test_audit_records_store_no_local_paths(self):
        checkout = self.ok("audit", "checkout", self.id, "verify-1").strip()
        home = str(Path.home())
        repo_forms = {str(self.repo), os.path.realpath(self.repo)}
        repo_text = " ".join(f"{r}/app.py" for r in sorted(repo_forms))
        self.record(self.id, "findings", {"reviewer": "general", "lens": "generalist", "findings": [
            finding(what=f"Traceback: File \"{repo_text}\", line 3; see {home}/.bashrc")]})
        self.record(self.id, "issues", {"issues": [
            {"finding_ids": ["general-1"], "title": "Crash", "location": f"{self.repo}/app.py:3",
             "description": "d", "severity": "bug"}]})
        audit_dir = str(self.dir)
        self.record(self.id, "verifications", {"results": [result(
            "I1", files=[{"path": f"{checkout}/repro.sh", "content": f"cd {checkout}\n"}],
            command=f"cd {checkout} && sh repro.sh > {audit_dir}/out.txt",
            output=f"{os.path.realpath(checkout)}\nFile \"{self.repo}/app.py\" in {home}",
            explanation=f"pwd was {checkout}/sub; the log is in {audit_dir}/out.txt")]})
        self.ok("audit", "report", self.id)
        texts = {"records": self.stored(self.info), "report.md": (self.dir / "report.md").read_text()}
        secrets = {checkout, os.path.realpath(checkout), audit_dir, home, *repo_forms}
        for where, text in texts.items():
            for secret in secrets:
                self.assertNotIn(secret, text, where)
        records = texts["records"]
        self.assertIn("<repo>/app.py", records)
        self.assertIn("~/.bashrc", records)
        self.assertIn("<checkout>/repro.sh", records)
        self.assertIn("<checkout>/sub", records)
        self.assertIn("<audit>/out.txt", records)


class AuditRecordsReportTests(AuditFixture):
    def test_audit_records_report_orders_issues_and_tallies_reviewers(self):
        info = self.start_audit()
        self.three_reviewers(info["id"])
        self.record(info["id"], "verifications", {"results": [result("I1"), result("I3", "refuted")]})
        out = self.ok("audit", "report", info["id"]).splitlines()
        path = Path(info["dir"]) / "report.md"
        self.assertEqual(out, [str(path), "4 issues: 1 confirmed, 0 unconfirmed, 1 refuted, "
                                          "1 not yet verified, 1 nit"])
        text = path.read_text()
        headings = [line for line in text.splitlines() if line.startswith("#")]
        self.assertEqual(headings, [
            f"# Audit {info['id']}", "## Confirmed issues", "### I1: Crash on an empty argument",
            "## Unconfirmed issues", "## Refuted issues", "## Not yet verified",
            "## Nits (not verified)", "## Reviewers"])
        confirmed = text.split("## Unconfirmed issues")[0]
        for part in ("- Location: `app.py:3`", "- Severity: bug", "- Kind: behaviour",
                     "- Found by: edge-cases, general", "The empty string is indexed.",
                     "File written: `repro.sh`", "python3 app.py ''", "sh repro.sh", "IndexError"):
            self.assertIn(part, confirmed)
        self.assertIn("- I3 (risk) `app.py:3`: Prints untrusted input (found by safety)", text)
        self.assertIn("- I2 (bug) `app.py:2`: Crash with no argument (found by edge-cases)", text)
        self.assertIn("- I4 (nit) `app.py:1`: Unused import (found by general)", text)
        self.assertIn("| edge-cases | edge cases | 2 | 1 | 0 |", text)
        self.assertIn("| general | generalist | 2 | 1 | 0 |", text)
        self.assertIn("| safety | safety | 1 | 0 | 0 |", text)

    def test_audit_records_report_counts_what_only_one_reviewer_found(self):
        info = self.start_audit()
        self.three_reviewers(info["id"])
        self.record(info["id"], "verifications", {"results": [result("I2"), result("I3", kind="safety")]})
        text = Path(self.ok("audit", "report", info["id"]).splitlines()[0]).read_text()
        self.assertIn("| edge-cases | edge cases | 2 | 1 | 1 |", text)
        self.assertIn("| general | generalist | 2 | 0 | 0 |", text)
        self.assertIn("| safety | safety | 1 | 1 | 1 |", text)

    def test_audit_records_demo_report(self):
        info = self.start_audit("app.py")
        print()
        print("$ quasar.py audit start app.py")
        print(json.dumps({k: v for k, v in info.items() if k != "dir"}))
        print("$ quasar.py audit record <id> findings ... (three reviewers)")
        print("$ quasar.py audit record <id> issues ...")
        print(self.three_reviewers(info["id"]).rstrip())
        print("$ quasar.py audit record <id> verifications ...")
        print(self.record(info["id"], "verifications", {"results": [
            result("I1"), result("I2", "unconfirmed"), result("I3", "refuted", "safety")]}).rstrip())
        print("$ quasar.py audit report <id>")
        out = self.ok("audit", "report", info["id"]).splitlines()
        print("<audit dir>/report.md")
        print(out[1])
        text = (Path(info["dir"]) / "report.md").read_text()
        print("--- report.md: headings, counts, one-line issues and the reviewer tally ---")
        keep = [line for line in text.splitlines()
                if line.startswith(("#", "- ", "| ", "Commit ", "None.")) or " issues: " in line]
        self.assertLess(len(keep), 50)
        print("\n".join(keep))
        self.assertIn("1 confirmed", out[1])


class AuditRecordsNebulaListingTests(AuditFixture):
    def listings(self):
        return [self.run_cli(*argv) for argv in (
            ("list",), ("findings",), ("findings", "--json"), ("judge-report", "demo"),
            ("judge-report", "demo", "--all"), ("signals", "--json"), ("signals",), ("lessons",),
            ("lessons", "--check"))]

    def test_audit_records_nebula_commands_skip_the_audits_folder(self):
        self.write_nebula([phase("one")])
        before = self.listings()
        info = self.start_audit()
        self.ok("audit", "checkout", info["id"], "v1")
        self.three_reviewers(info["id"])
        after = self.listings()
        self.assertEqual(before, after)
        self.assertNotIn("audits", self.ok("list"))
        self.assertIn("no nebula named audits", self.refused("findings", "audits"))

    def test_audit_records_audits_is_a_reserved_nebula_name(self):
        for argv in (("validate", "audits"), ("start", "audits", "one"), ("dir", "audits"),
                     ("status", "audits")):
            self.assertIn("reserved", self.refused(*argv))
        self.assertFalse((nebula_store.quasar_home() / nebula_store.repo_key(self.repo) / "audits").exists())


if __name__ == "__main__":
    unittest.main()
