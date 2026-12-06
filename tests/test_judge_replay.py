"""Offline fixtures and regressions for the paired fast judge replay."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "../scripts"))

import audit
import experiment
import judge
import judge_replay as replay
import quasar

DEFINITION = Path(__file__).resolve().parent.parent / "evals/fast-judge-evidence.json"


def definition():
    return json.loads(DEFINITION.read_text())


def fixture(group, step, label, *, real=False):
    sha = f"{step:040x}"
    proof = f"# Proof: fixture\n\nCommit: `{sha}`\n"
    phase = {"body": "## Done when\n- The displayed count is zero.", "lands": True}
    provenance = {"kind": "ledger" if real else "fixture", "base": "a" * 40,
                  "reviewed_at": f"2026-12-{step:02d}T00:00:00Z", "checked_sha": sha,
                  "reviewed_sha": sha, "verdict": label, "proof_hash": replay.digest(proof.encode()),
                  "spec_hash": "a" * 64, "nebula_hash": "b" * 64, "review_receipt": "fixture",
                  "round_hash": "c" * 64, "ledger_prefix_hash": "d" * 64}
    case = replay.real_case(group, "display", sha, label, phase, proof, "", "", provenance)
    if not real:
        case["source"] = "scripted"
        case["data"]["variants"] = {
            "paraphrase": "- The display reads zero.",
            "flip-fact": {"proof": proof + "\nThe displayed count is one.\n", "diff": ""},
        }
    return case


def archive_fixture(group, step, label):
    case = fixture(group, step, label, real=True)
    data = case["data"]
    phase_text = "---\nid: display\n---\n" + data["phase_file"]["body"]
    nebula_text = "---\ntitle: Fixture\n---\n## Goal\nCheck replay.\n"
    _, data["phase_file"]["body"] = quasar.parse_frontmatter(phase_text)
    meta, body = quasar.parse_frontmatter(nebula_text)
    data["provenance"].update(
        kind="archive", phase_spec=phase_text, nebula_spec=nebula_text,
        spec_hash=replay.digest(phase_text.encode()),
        nebula_hash=replay.digest(json.dumps([meta, quasar.sections(body)], sort_keys=True).encode()),
        capture_source="fixture capture log",
    )
    case["id"] += "--archive"
    return case


def fake_arm(options, case):
    value = .75 if case["label"] == "fail" else .25
    if options["variant"] == "flip-fact":
        value = 1 - value
    return {"output": {"risk_score": value, "criteria": {}, "budget": {"unit": "fixture"}},
            "latency_ms": 4, "input_tokens": 15, "cost_usd": None, "error": None}


def demo():
    exp = definition()
    assert experiment.experiment_problem(exp) is None
    cases = [fixture("older", 1, "pass"), fixture("older", 2, "fail"),
             fixture("later", 3, "pass"), fixture("later", 4, "fail")]
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        run_dir = experiment.runs_dir(root) / exp["name"]
        for c in cases:
            assert experiment.case_problem(c) is None
            audit.write_json(experiment.cases_dir(root) / f"{c['id']}.json", c)
        with (mock.patch.object(quasar, "repo_root", return_value=root),
              mock.patch.object(experiment, "experiments_dir", return_value=root),
              mock.patch.dict(experiment.ARMS, {replay.KIND: fake_arm})):
            assert experiment.run(str(DEFINITION), None) == exp["name"]
            assert experiment.run(str(DEFINITION), None) == exp["name"]
            report = experiment.report(exp["name"])
        assert replay.frozen_snapshot(run_dir)["split"] == replay.split_cases(cases)
        rows = experiment.read_results(run_dir / "results.jsonl")
        assert len(rows) == 2 * len(cases) * 3 * 4
        result = json.loads(report.split("\n\n", 1)[1])
        assert result["status"] == "inconclusive"
        for arm in result["arms"].values():
            assert arm["synthetic"]["n"] == 4 and arm["synthetic"]["unattempted"] == 0
            assert arm["synthetic_variants"]["flip-fact"]["probability_flips"] == 4
            assert arm["real_fit"]["n"] == arm["real_test"]["n"] == 0
        return result


def veto_cases():
    """Eight real cases; the baseline vetoes the risk 0.3 pass and the risk 0.3 fail."""
    cases = [fixture(f"g{i}", i + 1, "fail" if i % 2 else "pass", real=True) for i in range(8)]
    risks = [.3, .3, .6, .2, .1, .1, .1, .1]
    rows = {c["id"]: {"error": None, "output": {"risk_score": r, "vetoed_by": []}}
            for c, r in zip(cases, risks)}
    for c in cases[:2]:
        rows[c["id"]]["output"]["vetoed_by"] = ["claims_backed"]
    return cases, rows


def veto_demo():
    cases, rows = veto_cases()
    flags = replay.rank_flags(cases, rows)
    vetoed, higher = cases[1]["id"], cases[2]["id"]
    assert flags == {cases[0]["id"], vetoed} and higher not in flags
    cutoff = replay.fit_policy(cases, rows)
    assert cutoff == float("inf")
    assert replay.action(rows[vetoed], cutoff) == "flag"
    assert replay.action(rows[higher], cutoff) == "clear"
    return rows[vetoed]["output"]["risk_score"], rows[higher]["output"]["risk_score"]


class ReplayTests(unittest.TestCase):
    def test_demo(self):
        demo()

    def test_group_split_and_units(self):
        cases = [fixture("older", 1, "fail", real=True), fixture("older", 2, "fail", real=True),
                 fixture("older", 3, "pass", real=True), fixture("later", 4, "pass", real=True)]
        selected, skipped = replay.select_cases(cases)
        self.assertEqual(skipped["other_eligible_revisions"], 1)
        self.assertEqual(set(replay.split_cases(selected)["fit"]), {cases[0]["id"], cases[2]["id"]})
        conflicting = copy.deepcopy(cases[0])
        conflicting["label"] = "pass"
        _, skipped = replay.select_cases([*cases, conflicting])
        self.assertEqual(skipped["conflicting_exact_sha"], 1)

    def test_capture_rejects_same_sha_edited_bytes(self):
        case = fixture("alpha", 1, "pass", real=True)
        data = case["data"]
        self.assertIsNone(experiment.case_problem(case))
        data["proof"] += "edited output\n"
        self.assertIn("capture digest", experiment.case_problem(case))
        with tempfile.TemporaryDirectory() as folder:
            neb = type("Neb", (), {"proofs_dir": Path(folder)})()
            (neb.proofs_dir / "display.md").write_text(data["proof"])
            ph = {"checked_sha": data["sha"], "proof_hash": data["provenance"]["proof_hash"]}
            self.assertEqual(replay.capture_proof(neb, "display", data["sha"], ph, {})[1],
                             "mismatched_capture_digest")
            self.assertEqual(replay.capture_proof(neb, "display", "0" * 40, ph,
                                                {"proof_hash": ph["proof_hash"]})[1], "missing_exact_proof")
            self.assertEqual(replay.capture_proof(neb, "display", data["sha"], {}, {})[1],
                             "missing_capture_digest")

    def test_import_checks_historical_base_round_and_capture(self):
        case = fixture("run", 1, "fail", real=True)
        data = case["data"]
        sha, proof = data["sha"], data["proof"]
        p = data["provenance"]
        integration = "f" * 40
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "historical-replay"
            root.mkdir()
            neb = mock.Mock(dir=root, proofs_dir=root / "proofs", reviews_dir=root / "reviews",
                            state_path=root / "state.json")
            phase = {**data["phase_file"], "hash": p["spec_hash"], "checks": ["exact-check"]}
            neb.load_spec.return_value = ({}, {"display": phase}, [], [])
            neb.nebula_hash.return_value = p["nebula_hash"]
            audit.write_json(neb.state_path, {"base_sha": p["base"], "phases": {
                "prep": {"merge_index": 1, "commit": integration},
                "display": {"counts": {"checks": 1, "failed_reviews": 1}}}})
            (neb.proofs_dir / "display").mkdir(parents=True)
            archived = neb.proofs_dir / "display" / "001.md"
            archived.write_text(proof)
            (neb.reviews_dir / "display").mkdir(parents=True)
            (neb.reviews_dir / "display" / "001.md").write_text(f"Verdict: fail at {sha}\n")
            events = [
                {"event": "land", "phase": "prep", "sha": integration, "outcome": "landed"},
                {"event": "start", "phase": "display", "spec_hash": p["spec_hash"],
                 "nebula_hash": p["nebula_hash"]},
                {"event": "check", "phase": "display", "sha": sha, "ok": True,
                 "proof_hash": p["proof_hash"]},
                {"event": "review", "phase": "display", "sha": sha, "verdict": "fail", "round": 1},
            ]
            path = root / "ledger.jsonl"
            path.write_text("".join(json.dumps({**e, "ts": p["reviewed_at"]}) + "\n" for e in events))
            diff = mock.Mock(return_value=("historical diff", ""))
            found, skipped, conflicts = replay.read_nebula(root, neb, diff, experiment.VERDICT_LINE)
            self.assertFalse(conflicts)
            diff.assert_called_once_with(root, integration, sha)
            self.assertFalse(+skipped)
            self.assertEqual(len(found), 1)
            self.assertIsNone(experiment.case_problem(found[0]))
            self.assertEqual(found[0]["data"]["facts"]["check_results"],
                             {"sha": sha, "commands": {"exact-check": "0"}})
            archived.write_text(proof + "same-SHA edit\n")
            found, skipped, conflicts = replay.read_nebula(root, neb, diff, experiment.VERDICT_LINE)
            self.assertFalse(conflicts)
            self.assertFalse(found)
            self.assertEqual(skipped["replay_mismatched_capture_digest"], 1)

            (neb.reviews_dir / "display" / "002.md").write_text(f"Verdict: pass at {sha}\n")
            with path.open("a") as out:
                json.dump({**events[-1], "ts": p["reviewed_at"], "round": 2, "verdict": "pass"}, out)
                out.write("\n")
            found, _, conflicts = replay.read_nebula(root, neb, diff, experiment.VERDICT_LINE)
            self.assertFalse(found)
            self.assertEqual(conflicts, {(root.name, "display", sha)})
            neb.load_spec.return_value = ({}, {}, ["missing phase spec"], [])
            found, skipped, conflicts = replay.read_nebula(root, neb, diff, experiment.VERDICT_LINE)
            self.assertFalse(found)
            self.assertEqual(skipped["replay_invalid_spec"], 1)
            self.assertEqual(conflicts, {(root.name, "display", sha)})

    def test_proof_round_recovers_a_rejected_commit_from_the_check_archive(self):
        rejected, accepted = fixture("run", 1, "fail", real=True), fixture("run", 2, "pass", real=True)
        p = rejected["data"]["provenance"]
        integration = "f" * 40
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "proof-rounds"
            root.mkdir()
            neb = mock.Mock(dir=root, proofs_dir=root / "proofs", reviews_dir=root / "reviews",
                            state_path=root / "state.json")
            phase = {**rejected["data"]["phase_file"], "hash": p["spec_hash"], "checks": []}
            neb.load_spec.return_value = ({}, {"display": phase}, [], [])
            neb.nebula_hash.return_value = p["nebula_hash"]
            audit.write_json(neb.state_path, {"base_sha": p["base"], "phases": {
                "prep": {"merge_index": 1, "commit": integration},
                "display": {"counts": {"checks": 2, "failed_reviews": 1},
                            "checked_sha": accepted["data"]["sha"],
                            "proof_hash": accepted["data"]["provenance"]["proof_hash"]}}})
            (neb.reviews_dir / "display").mkdir(parents=True)
            events = [{"event": "land", "phase": "prep", "sha": integration, "outcome": "landed"},
                      {"event": "start", "phase": "display", "spec_hash": p["spec_hash"],
                       "nebula_hash": p["nebula_hash"]}]
            archive = neb.proofs_dir / "display" / quasar.CHECK_PROOFS
            for round_, case in enumerate((rejected, accepted), 1):
                data = case["data"]
                quasar.keep_check_proof(archive, data["proof"].encode())
                (neb.reviews_dir / "display" / f"{round_:03d}.md").write_text(
                    f"Verdict: {case['label']} at {data['sha']}\n")
                events += [{"event": "check", "phase": "display", "sha": data["sha"], "ok": True,
                            "proof_hash": data["provenance"]["proof_hash"]},
                           {"event": "review", "phase": "display", "sha": data["sha"],
                            "verdict": case["label"], "round": round_}]
            (neb.proofs_dir / "display.md").write_text(accepted["data"]["proof"])
            (root / "ledger.jsonl").write_text(
                "".join(json.dumps({**e, "ts": p["reviewed_at"]}) + "\n" for e in events))
            diff = mock.Mock(return_value=("historical diff", ""))

            def replayed():
                found, skipped, conflicts = replay.read_nebula(root, neb, diff, experiment.VERDICT_LINE)
                self.assertFalse(conflicts)
                return {(c["data"]["sha"], c["label"]) for c in found}, +skipped

            both = {(rejected["data"]["sha"], "fail"), (accepted["data"]["sha"], "pass")}
            self.assertEqual(replayed(), (both, {}))
            first = archive / "001.md"
            proof = first.read_bytes()
            first.write_bytes(proof + b"same-SHA edit\n")
            self.assertEqual(replayed(), ({(accepted["data"]["sha"], "pass")},
                                          {"replay_mismatched_capture_digest": 1}))
            first.unlink()
            self.assertEqual(replayed(), ({(accepted["data"]["sha"], "pass")},
                                          {"replay_missing_exact_proof": 1}))
            # A folder written before per-check archives, with the rejected proof kept only
            # as a restart archive, gives the same cases as before.
            (neb.proofs_dir / "display" / "000.md").write_bytes(proof)
            (archive / "002.md").unlink()
            self.assertEqual(replayed(), (both, {}))

    def test_rebuild_preserves_imports_and_publishes_conflicting_commits(self):
        archive = archive_fixture("history", 1, "pass")
        synthetic = fixture("fixture", 3, "fail")
        untouched = fixture("history", 2, "fail", real=True)
        old = fixture("old-history", 4, "pass", real=True)
        key = ("history", "display", archive["data"]["sha"])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for case in (archive, synthetic):
                path = root / f"{case['id']}.json"
                audit.write_json(path, case)
                with (mock.patch.object(quasar, "repo_root", return_value=root),
                      mock.patch.object(experiment, "experiments_dir", return_value=root)):
                    self.assertEqual(experiment.add_case(str(path)), case["id"])
            audit.write_json(experiment.cases_dir(root) / f"{old['id']}.json", old)
            with (mock.patch.object(quasar, "repo_root", return_value=root),
                  mock.patch.object(experiment, "experiments_dir", return_value=root),
                  mock.patch.dict(experiment.CASE_BUILDERS,
                                  {replay.KIND: lambda *_: ([untouched], {}, {key})}, clear=True)):
                experiment.build_cases(rebuild=True, exclude=[])
            cases = experiment.load_cases(root)
            self.assertCountEqual(cases, [archive, synthetic, untouched])
            manifest = experiment.replay_snapshot(root, definition(), None)
            self.assertEqual(manifest["ledger_conflicts"], [list(key)])
            self.assertEqual(manifest["exclusions"]["replay_conflicting_sha"], 1)
            self.assertCountEqual(manifest["cases"], [synthetic, untouched])

    def test_fitted_comparison_is_inconclusive_when_baseline_exceeds_budget(self):
        exp = definition()
        cases = [fixture(group, step, label, real=True)
                 for group, step, label in (("fit", 1, "pass"), ("fit", 2, "fail"),
                                            ("test", 3, "pass"), ("test", 4, "fail"))]
        manifest = replay.snapshot(exp, cases, {}, None)
        rows = []
        for case, arm, variant in replay.jobs(manifest):
            row = fake_arm({"variant": variant}, case)
            if case["group"] == "fit" and arm["name"] == "baseline":
                row["output"]["risk_score"] = None
            rows.append({**row, "case": case["id"], "arm": arm["name"], "variant": variant})
        report = replay.analyze(manifest, rows, experiment.fit_temperature, experiment.scaled)
        self.assertEqual(report["selected_on_fit"], "typed")
        self.assertEqual(report["status"], "inconclusive")
        self.assertIn("no eligible fitted comparison", report["reasons"])
        self.assertIsNone(report["arms"]["baseline"]["real_test"]["caught"])
        self.assertEqual(report["arms"]["typed"]["real_test"]["caught"], 0)

    def test_thresholds_ties_and_missing_scores(self):
        cases = [fixture(f"g{i}", i + 1, "fail" if i % 2 else "pass", real=True) for i in range(8)]
        rows = {c["id"]: {"error": None, "output": {"risk_score": .6}} for c in cases}
        self.assertEqual(replay.rank_flags(list(reversed(cases)), rows), {c["id"] for c in cases[:2]})
        self.assertEqual(replay.fit_policy(cases, rows), float("inf"))
        del rows[cases[0]["id"]]
        del rows[cases[1]["id"]]
        outcome = replay.outcomes(cases, rows, replay.fit_policy(cases, rows))
        self.assertEqual((outcome["unattempted"], outcome["defer"], outcome["caught"]), (2, 2, 1))
        del rows[cases[2]["id"]]
        self.assertIsNone(replay.fit_policy(cases, rows))
        self.assertEqual(replay.criterion_metrics(cases, rows), {"expected": 8, "paired": 0})

    def test_baseline_vetoes_rank_first_and_use_review_slots(self):
        cases, rows = veto_cases()
        self.assertEqual(veto_demo(), (.3, .6))
        # Two vetoes fill both slots; a third pushes the arm past its budget.
        self.assertEqual(replay.fit_policy(cases, rows), float("inf"))
        rows[cases[3]["id"]]["output"]["vetoed_by"] = ["done_1"]
        self.assertIsNone(replay.fit_policy(cases, rows))
        rows[cases[3]["id"]]["output"]["vetoed_by"] = []
        rows[cases[3]["id"]]["output"]["risk_score"] = None
        self.assertIsNone(replay.fit_policy(cases, rows))
        # One veto leaves one slot for the unvetoed scores.
        cases, rows = veto_cases()
        rows[cases[0]["id"]]["output"]["vetoed_by"] = []
        self.assertEqual(replay.fit_policy(cases, rows), .6)
        self.assertEqual(replay.action(rows[cases[1]["id"]], .6), "flag")
        self.assertEqual(replay.action(rows[cases[0]["id"]], .6), "clear")
        for cutoff in (0, .5, 1, float("inf")):
            self.assertEqual(replay.action(rows[cases[1]["id"]], cutoff), "flag")
        self.assertEqual(replay.action(rows[cases[1]["id"]], None), "unfitted")
        deferred = {"error": None, "output": {"risk_score": None, "vetoed_by": ["done_1"]}}
        self.assertEqual(replay.action(deferred, float("inf")), "defer")
        self.assertFalse(replay.vetoed(deferred))

    def test_rows_without_vetoes_rank_and_fit_as_before(self):
        cases, rows = veto_cases()
        typed = {cid: {"error": None, "output": {"risk_score": row["output"]["risk_score"],
                                                  "vetoed_by": []}}
                 for cid, row in rows.items()}
        legacy = {cid: {"error": None, "output": {"risk_score": row["output"]["risk_score"]}}
                  for cid, row in rows.items()}
        for table in (typed, legacy):
            self.assertFalse(any(map(replay.vetoed, table.values())))
            self.assertEqual(replay.rank_flags(cases, table), {cases[2]["id"], cases[0]["id"]})
            self.assertEqual(replay.fit_policy(cases, table), .6)
            self.assertEqual([replay.action(table[c["id"]], .6) for c in cases],
                             ["clear", "clear", "flag"] + ["clear"] * 5)
        report = replay.analyze(*self.veto_report(cases, rows, legacy))
        self.assertEqual(report["arms"]["baseline"]["fit_cutoff"], "deferrals and vetoes only")
        self.assertEqual(report["arms"]["typed"]["fit_cutoff"], .6)

    @staticmethod
    def veto_report(cases, baseline, other):
        exp = definition()
        manifest = {"experiment": exp, "cases": cases, "exclusions": {},
                    "split": {"fit": [c["id"] for c in cases], "test": []}}
        results = []
        for arm in exp["arms"]:
            table = baseline if arm["name"] == "baseline" else other
            results += [{"error": None, "output": {**table[c["id"]]["output"], "budget": {}},
                         "case": c["id"], "arm": arm["name"], "variant": "original",
                         "latency_ms": 1, "input_tokens": 1} for c in cases]
        return manifest, results, experiment.fit_temperature, experiment.scaled

    def test_baseline_replay_output_carries_vetoes(self):
        exp = definition()
        c = fixture("fixture", 1, "fail")

        def ask(config, state, questions):
            values = {q.id: {"accept": .9, "redo": .05, "stop": .05} if q.type == "choice"
                      else (.05 if q.id == questions[0].id else .95) for q in questions}
            return judge.Answers(values, 10, config.model)

        options = {"settings": exp["replay"], "variant": "original"}
        with mock.patch.object(judge, "ask", side_effect=ask):
            baseline = replay.run_arm({**options, "profile": "baseline"}, c)
        self.assertEqual(len(baseline["output"]["vetoed_by"]), 1)
        self.assertTrue(replay.vetoed(baseline))

    def test_frozen_inputs_and_denominators(self):
        exp = definition()
        exp["replay"]["max_requests"] = 1
        cases = [fixture("older", 1, "pass", real=True), fixture("later", 2, "fail", real=True)]
        manifest = replay.snapshot(exp, cases, {}, None)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            replay.run_frozen(root, manifest, lambda _, opts, c, sec: fake_arm(opts, c))
            rows = experiment.read_results(root / "results.jsonl")
            report = replay.analyze(manifest, rows, experiment.fit_temperature, experiment.scaled)
            self.assertEqual(report["arms"]["baseline"]["real_test"]["unattempted"], 1)
            self.assertEqual(report["arms"]["typed"]["real_fit"]["unattempted"], 1)
            self.assertEqual(report["status"], "inconclusive")
            cases[0]["data"]["notes"] = "a later note"
            with self.assertRaisesRegex(quasar.QuasarError, "inputs changed"):
                replay.run_frozen(root, replay.snapshot(exp, cases, {}, None), None)

    def test_interrupted_first_run_reports_and_resumes_past_torn_record(self):
        exp = definition()
        cases = [fixture("older", 1, "pass"), fixture("later", 2, "fail")]
        calls = []

        def interrupted(options, case):
            if len(calls) == 3:
                raise KeyboardInterrupt
            calls.append(options["variant"])
            return fake_arm(options, case)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run_dir = experiment.runs_dir(root) / exp["name"]
            for c in cases:
                audit.write_json(experiment.cases_dir(root) / f"{c['id']}.json", c)
            with (mock.patch.object(quasar, "repo_root", return_value=root),
                  mock.patch.object(experiment, "experiments_dir", return_value=root)):
                with (mock.patch.dict(experiment.ARMS, {replay.KIND: interrupted}),
                      self.assertRaises(KeyboardInterrupt)):
                    experiment.run(str(DEFINITION), None)
                journal = run_dir / "results.jsonl"
                with journal.open("a") as out:
                    out.write('{"case": "torn')
                first = json.loads(experiment.report(None).split("\n\n", 1)[1])
                self.assertEqual(first["arms"]["typed"]["synthetic"]["unattempted"], 1)
                self.assertEqual(first["arms"]["baseline"]["synthetic"]["errors"], 1)
                with mock.patch.dict(experiment.ARMS, {replay.KIND: fake_arm}):
                    experiment.run(str(DEFINITION), None)
                final = json.loads(experiment.report(exp["name"]).split("\n\n", 1)[1])
            rows = experiment.read_results(journal)
            attempts = {(r["case"], r["arm"], r["variant"]) for r in rows}
            self.assertEqual(len(attempts), len(cases) * 3 * 4)
            for arm in final["arms"].values():
                self.assertEqual(arm["synthetic"]["unattempted"], 0)
            self.assertEqual(final["arms"]["baseline"]["synthetic"]["errors"], 1)

    def test_diff_only_fact_flip_keeps_verified_check_receipt(self):
        exp = definition()
        c = fixture("fixture", 1, "fail")
        receipt = {"sha": c["data"]["sha"], "commands": {"exact-check": "0"}}
        c["data"]["facts"]["check_results"] = receipt
        seen = []

        def score(config, phase, spec, facts, *rest, profile):
            seen.append(facts.get("check_results"))
            return {"error": None, "model": config.model, "criteria": {}, "risk_score": .5,
                    "vetoed_by": [], "defer_reason": None, "budget": {}, "profile": profile,
                    "template_version": 1, "latency_ms": 1, "input_tokens": 1}

        options = {"settings": exp["replay"], "variant": "flip-fact", "profile": "typed"}
        with mock.patch.object(judge, "score_review", side_effect=score):
            c["data"]["variants"]["flip-fact"] = {"proof": c["data"]["proof"], "diff": "+changed\n"}
            replay.run_arm(options, c)
            c["data"]["variants"]["flip-fact"]["proof"] += "\nThe displayed count is one.\n"
            replay.run_arm(options, c)
        self.assertEqual(seen, [receipt, None])

    def test_isotonic_needs_scored_fit_groups(self):
        def cases(groups):
            return [{"id": f"{g}-{i}", "group": g, "label": "fail" if i % 2 else "pass"}
                    for g in groups for i in range(40 // len(groups))]

        unscored = [{"id": f"empty{g}", "group": f"empty{g}", "label": "fail"} for g in range(4)]
        for fit, expected in ((cases(["one"]) + unscored, False),
                              (cases([f"g{i}" for i in range(5)]), True)):
            rows = {c["id"]: {"error": None,
                              "output": {"risk_score": (int(c["id"].split("-")[1]) % 5 + 1) / 6}}
                    for c in fit if not c["id"].startswith("empty")}
            result = replay.calibrate(fit, fit, rows, experiment.fit_temperature, experiment.scaled)
            self.assertEqual(result["fit_scored"], 40)
            self.assertEqual("isotonic" in result, expected)

    def test_actual_profiles_and_option_order(self):
        exp = definition()
        c = fixture("fixture", 1, "fail")
        options = {"settings": exp["replay"], "variant": "reverse-options", "profile": "baseline"}
        seen = []

        def ask(config, state, questions):
            seen.append([(q.id, list(q.criteria or {})) for q in questions])
            values = {q.id: dict.fromkeys(q.criteria, 1 / len(q.criteria)) if q.type == "choice"
                      else .1 for q in questions}
            return judge.Answers(values, 10, config.model)

        with mock.patch.object(judge, "ask", side_effect=ask):
            self.assertIsNone(replay.run_arm(options, c)["error"])
            for profile in ("typed", "typed_compact"):
                result = replay.run_arm({**options, "profile": profile}, c)
                self.assertIsNone(result["error"])
                self.assertIn("done_1", result["output"]["criteria"])
        self.assertEqual(seen[1][0][1], list(reversed(judge.TYPED_OPTIONS)))
        self.assertEqual(seen[1], seen[2])


if __name__ == "__main__":
    if sys.argv[1:] == ["--proof"]:
        result = demo()
        print("Offline paired replay: grouped fit and test fixture snapshots")
        print("Real fit and held-out test: 0 cases in each arm")
        for name, metrics in result["arms"].items():
            n = metrics["synthetic"]["n"]
            flips = metrics["synthetic_variants"]["flip-fact"]["probability_flips"]
            print(f"{name}: {n} scored fixture cases, {flips} paired fact-flip probability changes")
        print("Decision: inconclusive because real held-out support is inadequate")
        vetoed, unvetoed = veto_demo()
        print(f"Baseline veto priority: vetoed case (risk {vetoed:.2f}) flagged ahead of "
              f"unvetoed case (risk {unvetoed:.2f})")
    else:
        unittest.main()
