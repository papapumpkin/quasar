"""Fixture-backed tests for advisory criterion scoring."""

import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import test_quasar as fixtures
from fake_judge_server import FakeJudge, choice, noul

judge, quasar = fixtures.judge, fixtures.quasar
SHA = "a" * 40
SPEC = {"goal": "Rotate keys", "done when": "- Rotation updates the key and records its version."}
DIFF = "diff --git a/rotation.py b/rotation.py\n@@ -1 +1 @@\n+rotation_version = 2\n"
PROOF = fixtures.proof_text(("verify", 0, ["rotation version 2"]), sha=SHA)
SATISFIED = {"satisfied": 0.8, "violated": 0.15, "insufficient_evidence": 0.05}
VIOLATED = {"satisfied": 0.15, "violated": 0.8, "insufficient_evidence": 0.05}
INSUFFICIENT = {"satisfied": 0.15, "violated": 0.05, "insufficient_evidence": 0.8}
# A proof and diff receipts that share no term with SPEC's criterion, and one that does.
LINT = fixtures.proof_text(("lint", 0, ["clean"]), sha=SHA)
UNRELATED_HUNK = "diff --git a/notes.txt b/notes.txt\n@@ -1 +1 @@\n+" + "z" * 10000 + "\n"
RELEVANT_HUNK = ("diff --git a/rotation.py b/rotation.py\n@@ -1 +1 @@\n"
                 "+rotation_version = 2  # records the version " + "z" * 10000 + "\n")


def unrelated_files(count):
    return "".join(f"diff --git a/notes_{i}.txt b/notes_{i}.txt\n@@ -1 +1 @@\n+zzz\n"
                   for i in range(count))


FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "judge_templates.json").read_text())
FIXED = FIXTURE["input"]
FIXED_ITEMS = judge.done_when_items(FIXED["spec"]["done when"], include_prose=True)
GUIDANCE = "Check every required part"


def fixed_input(profile, template="criterion-v2", **kwargs):
    return judge.typed_fixed_input(FIXED["spec"], FIXED["facts"], FIXED["sha"], FIXED_ITEMS,
                                   profile=profile, template=template, **kwargs)


def digest(text):
    return judge.hashlib.sha256(text.encode("utf-8")).hexdigest()


def score(profile, url, *, spec=SPEC, proof=PROOF, diff=DIFF, config=None,
          notes="private coder notes", check_results=None):
    phase = fixtures.spec_phase(spec["done when"])
    facts = judge.phase_facts("M\0rotation.py\0", proof, SHA, SHA, phase)
    if check_results is not None:
        facts["check_results"] = check_results
    return judge.score_review(config or fixtures.judge_config(url), phase, spec, facts, proof,
                              diff, notes, SHA, profile=profile)


class CandidateTests(unittest.TestCase):
    def test_profiles_share_question_schema_and_preserve_raw_distribution(self):
        spec = {**SPEC, "done when": SPEC["done when"] + "\n- The old key is rejected."}
        with FakeJudge(answers={"done_1": choice(SATISFIED), "done_2": choice(VIOLATED)},
                       usage=True, model="fixture-model") as server:
            typed = score("typed", server.url, spec=spec)
            compact = score("typed_compact", server.url, spec=spec)
        first, second = [r["body"] for r in server.requests]
        self.assertEqual(first["questions"], second["questions"])
        self.assertEqual(list(first["questions"]), ["done_1", "done_2"])
        self.assertIn(judge.done_when_items(spec["done when"])[0],
                      first["questions"]["done_1"]["instructions"])
        self.assertEqual(first["questions"]["done_1"]["criteria"], judge.TYPED_OPTIONS)
        for record in (typed, compact):
            self.assertEqual(record["risk_score"], 0.8)
            self.assertIsNone(record["defer_reason"])
            self.assertEqual(record["criteria"], {"done_1": SATISFIED, "done_2": VIOLATED})
            self.assertEqual(record["input_tokens"], 1234)
            self.assertEqual(record["model"], "fixture-model")
            self.assertEqual(record["sha"], SHA)
            self.assertRegex(record["evidence_digest"], r"^[0-9a-f]{64}$")
            self.assertGreaterEqual(record["latency_ms"], 0)
            self.assertNotIn("private coder notes", json.dumps(record))
            self.assertNotIn("+rotation_version", json.dumps(record))
        self.assertEqual(typed["template_version"], compact["template_version"])

    def test_missing_compound_evidence_defers_even_if_another_criterion_is_violated(self):
        spec = {**SPEC, "done when": SPEC["done when"] + "\n- The old key is rejected."}
        with FakeJudge(answers={"done_1": choice(INSUFFICIENT), "done_2": choice(VIOLATED)}) as server:
            record = score("typed", server.url, spec=spec)
        self.assertIsNone(record["risk_score"])
        self.assertEqual(record["defer_reason"], "insufficient evidence")
        self.assertEqual(record["insufficient_criteria"], ["done_1"])

    def test_compound_criterion_requires_current_proof_even_with_supporting_diff(self):
        wording = (
            "a current proof command confirms its output",
            "the proof output must verify its result",
            "the outcome is demonstrated by the captured proof",
            "the check produces current proof for its output",
            "the captured proof establishes that the old key is rejected",
        )
        receipts = {"missing": None, "stale": PROOF.replace(SHA, "b" * 40),
                    "unknown": PROOF.replace(f"Commit: `{SHA}`", ""),
                    "empty": f"Commit: `{SHA}`"}
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            for profile in judge.TYPED_PROFILES:
                for phrase in wording:
                    spec = {**SPEC, "done when": f"- Rotation updates the key and {phrase}."}
                    for name, receipt in receipts.items():
                        with self.subTest(profile=profile, phrase=phrase, proof=name):
                            record = score(profile, server.url, spec=spec, proof=receipt)
                            state = server.requests[-1]["body"]["state"]
                            self.assertIn("+rotation_version = 2", state)
                            self.assertNotIn("rotation version 2", state)
                            self.assertEqual(record["criteria"]["done_1"], SATISFIED)
                            self.assertEqual(record["missing_criteria"], ["done_1"])
                            self.assertEqual(record["defer_reason"], "missing required evidence")
                            self.assertIsNone(record["risk_score"])
                    current = score(profile, server.url, spec=spec)
                    self.assertEqual(current["risk_score"], 0.15)
                    self.assertIn("rotation version 2", server.requests[-1]["body"]["state"])

    def test_ci_command_uses_current_check_receipt(self):
        spec = {**SPEC, "done when": "- `verify` passes."}
        receipt = {"sha": SHA, "commands": {"verify": "0"}}
        with FakeJudge(answers={"done_1": choice(INSUFFICIENT)}) as server:
            current = score("typed", server.url, spec=spec, check_results=receipt)
            stale = score("typed", server.url, spec=spec, proof=PROOF.replace(SHA, "b" * 40),
                          check_results={**receipt, "sha": "b" * 40})
            failed = score("typed", server.url, spec=spec,
                           check_results={**receipt, "commands": {"verify": "1"}})
            proof_only = score("typed", server.url, spec=spec)
        self.assertEqual(current["criteria"], {"done_1": INSUFFICIENT})
        self.assertEqual(current["objective_criteria"]["done_1"]["satisfied"], 1)
        self.assertEqual(current["risk_score"], 0)
        self.assertEqual(failed["risk_score"], 1)
        self.assertEqual(stale["defer_reason"], "missing required evidence")
        self.assertEqual(proof_only["objective_criteria"], {})
        self.assertEqual(proof_only["defer_reason"], "insufficient evidence")

    def test_typed_preserves_standalone_and_list_criteria_in_source_order(self):
        spec = {**SPEC, "done when": "- `verify` passes.\n\n"
                                    "The old key is rejected.\n"
                                    "The rejection is logged.\n\n"
                                    "2. Rotation does not interrupt existing jobs."}
        receipt = {"sha": SHA, "commands": {"verify": "0"}}
        with FakeJudge(answers={"done_1": choice(SATISFIED), "done_2": choice(VIOLATED),
                                "done_3": choice(SATISFIED)}) as server:
            for profile in judge.TYPED_PROFILES:
                with self.subTest(profile=profile):
                    record = score(profile, server.url, spec=spec, check_results=receipt)
                    body = server.requests[-1]["body"]
                    self.assertEqual(list(body["questions"]), ["done_1", "done_2", "done_3"])
                    self.assertIn("The old key is rejected. The rejection is logged.",
                                  body["questions"]["done_2"]["instructions"])
                    self.assertIn("Rotation does not interrupt existing jobs.",
                                  body["questions"]["done_3"]["instructions"])
                    self.assertNotIn("Rotation does not interrupt", body["state"])
                    self.assertEqual(record["risk_score"], 0.8)

    def test_compact_prioritizes_relevant_hunks_and_scores_after_an_unrelated_omission(self):
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            record = score("typed_compact", server.url, diff=UNRELATED_HUNK + DIFF)
        state = server.requests[0]["body"]["state"]
        self.assertIn("1 diff hunks omitted", state)
        self.assertIn("+rotation_version = 2", state)
        self.assertIn("rotation version 2", state)
        self.assertNotIn("zzzz", state)
        self.assertEqual(record["budget"]["omissions"], {"diff": 1, "proof": 0, "notes": True})
        self.assertEqual(record["budget"]["unit"], "utf8_byte_token_estimate")
        self.assertEqual(record["budget"]["affected_criteria"], [])
        self.assertIsNone(record["defer_reason"])
        self.assertEqual(record["risk_score"], 0.15)

    def test_compact_defers_when_the_only_relevant_hunk_is_omitted(self):
        diff = RELEVANT_HUNK + "diff --git a/notes.txt b/notes.txt\n@@ -1 +1 @@\n+zzz\n"
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            record = score("typed_compact", server.url, proof=LINT, diff=diff)
        state = server.requests[0]["body"]["state"]
        self.assertIn("1 diff hunks omitted", state)
        self.assertNotIn("rotation_version", state)
        self.assertIn("+zzz", state)
        self.assertEqual(record["budget"]["omissions"]["diff"], 1)
        self.assertEqual(record["budget"]["affected_criteria"], ["done_1"])
        self.assertEqual(record["defer_reason"], "omitted evidence")
        self.assertIsNone(record["risk_score"])

    def test_typed_scores_after_an_unrelated_diff_file_is_left_out_whole(self):
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            record = score("typed", server.url, proof=LINT, diff=DIFF + unrelated_files(200),
                           config=fixtures.judge_config(server.url, max_chars=4000))
        state = server.requests[0]["body"]["state"]
        self.assertRegex(state, r"\[\d+ files of the diff left out: no room\]")
        self.assertIn("+rotation_version = 2", state)
        self.assertEqual(record["budget"]["omissions"], {"proof": False, "diff": True})
        self.assertTrue(record["trimmed"])
        self.assertEqual(record["budget"]["affected_criteria"], [])
        self.assertIsNone(record["defer_reason"])
        self.assertEqual(record["risk_score"], 0.15)

    def test_typed_defers_when_the_only_relevant_diff_file_is_left_out(self):
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            record = score("typed", server.url, proof=LINT, diff=unrelated_files(200) + DIFF,
                           config=fixtures.judge_config(server.url, max_chars=4000))
        state = server.requests[0]["body"]["state"]
        self.assertRegex(state, r"\[\d+ files of the diff left out: no room\]")
        self.assertNotIn("rotation", state.split("## Diff", 1)[1])
        self.assertEqual(record["budget"]["omissions"], {"proof": False, "diff": True})
        self.assertEqual(record["budget"]["affected_criteria"], ["done_1"])
        self.assertEqual(record["defer_reason"], "omitted evidence")
        self.assertIsNone(record["risk_score"])

    def test_baseline_state_and_affected_criteria_are_unchanged_by_cuts(self):
        diff = DIFF + unrelated_files(200)
        with FakeJudge(answers={"verdict": choice({"accept": 0.8, "redo": 0.15, "stop": 0.05})},
                       defaults={"noul": noul(0.9)}) as server:
            config = fixtures.judge_config(server.url, max_chars=4000)
            record = score("baseline", server.url, proof=LINT, diff=diff, config=config)
        phase = fixtures.spec_phase(SPEC["done when"])
        facts = judge.phase_facts("M\0rotation.py\0", LINT, SHA, SHA, phase)
        questions = judge.questions_for(phase, facts)
        expected, trimmed = judge.build_state(SPEC, facts, LINT, diff, "private coder notes", SHA,
                                              config.max_chars - judge.question_chars(questions))
        self.assertTrue(trimmed)
        self.assertEqual(server.requests[0]["body"]["state"], expected)
        self.assertEqual(record["budget"]["affected_criteria"], [q.id for q in questions])
        self.assertEqual(record["budget"]["omissions"], {"proof": False, "diff": True})

    def test_compact_skips_an_oversized_high_ranking_hunk(self):
        huge = ("diff --git a/rotation.py b/rotation.py\n@@ -1 +1 @@\n"
                "+rotation updates the key and records its version " + "z" * 10000 + "\n")
        small = "@@ -5 +5 @@\n+rotation_version = 2\n"
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            for counter in (None, len):
                with self.subTest(counter=counter):
                    config = fixtures.judge_config(server.url, max_input_tokens=3500,
                                                   count_input_tokens=counter)
                    record = score("typed_compact", server.url, diff=huge + small, config=config)
                    state = server.requests[-1]["body"]["state"]
                    self.assertIn("+rotation_version = 2", state)
                    self.assertIn("rotation version 2", state)
                    self.assertIn("1 diff hunks omitted", state)
                    self.assertNotIn("zzzz", state)
                    self.assertLessEqual(record["budget"]["rendered_input"], 3500)
                    self.assertEqual(record["budget"]["affected_criteria"], [])
                    self.assertEqual(record["risk_score"], 0.15)

    def test_compact_leaves_a_differently_worded_omission_to_the_model(self):
        spec = {**SPEC, "done when": "- Rotation updates the key and rejects retired credentials."}
        omitted = ("diff --git a/verify.py b/verify.py\n@@ -1 +1 @@\n+accept_previous = True\n"
                   "+" + "z" * 10000 + "\n")
        with FakeJudge(answers={"done_1": choice(INSUFFICIENT)}) as server:
            record = score("typed_compact", server.url, spec=spec, diff=DIFF + omitted)
            state = server.requests[0]["body"]["state"]
        self.assertIn("+rotation_version = 2", state)
        self.assertNotIn("accept_previous", state)
        self.assertEqual(record["budget"]["affected_criteria"], [])
        self.assertEqual(record["defer_reason"], "insufficient evidence")
        self.assertIsNone(record["risk_score"])

    def test_compact_uses_affirmative_ci_evidence_despite_omitted_code(self):
        spec = {**SPEC, "done when": "- `verify` passes."}
        with FakeJudge(answers={"done_1": choice(INSUFFICIENT)}) as server:
            record = score("typed_compact", server.url, spec=spec, diff=DIFF + "+" + "z" * 10000,
                           check_results={"sha": SHA, "commands": {"verify": "0"}})
        self.assertEqual(record["budget"]["omissions"]["diff"], 1)
        self.assertIsNone(record["defer_reason"])
        self.assertEqual(record["risk_score"], 0)

    def test_compact_leaves_room_for_receipts_before_notes(self):
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            record = score("typed_compact", server.url, notes="private coder notes " * 1000)
        state = server.requests[0]["body"]["state"]
        self.assertIn("Coder report omitted", state)
        self.assertNotIn("private coder notes", state)
        self.assertIn("+rotation_version", state)
        self.assertEqual(record["risk_score"], 0.15)

    def test_cut_relevant_evidence_is_not_lost_while_some_is_kept(self):
        large = DIFF + "@@ -5 +5 @@\n+rotation_version = " + "z" * 10000
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            for profile in judge.TYPED_PROFILES:
                with self.subTest(profile=profile):
                    limits = {"max_chars": 3500, "max_input_tokens": 3500}
                    record = score(profile, server.url, diff=large,
                                   config=fixtures.judge_config(server.url, **limits))
                    self.assertTrue(record["trimmed"])
                    self.assertEqual(record["budget"]["affected_criteria"], [])
                    self.assertEqual(record["risk_score"], 0.15)

    def test_compact_budget_accounts_for_entire_schema(self):
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            config = fixtures.judge_config(server.url, count_input_tokens=len)
            full = score("typed_compact", server.url, diff="", proof=None, config=config)
            used = full["budget"]["rendered_input"]
            at_limit = score("typed_compact", server.url, diff="", proof=None,
                             config=replace(config, max_input_tokens=used))
            over = score("typed_compact", server.url, diff="", proof=None,
                         config=replace(config, max_input_tokens=used - 1))
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(at_limit["budget"]["unit"], "tokenizer")
        self.assertIsNone(at_limit["error"])
        self.assertEqual(over["defer_reason"], "oversize")
        body = server.requests[0]["body"]
        self.assertEqual(used, len(json.dumps({k: body[k] for k in ("state", "questions")},
                                               ensure_ascii=False, separators=(",", ":"))))

    def test_unsupported_criterion_format_and_profile(self):
        with FakeJudge() as server:
            with self.assertRaisesRegex(ValueError, "unsupported judge profile"):
                score("wrong", server.url)
            record = score("typed", server.url, spec={**SPEC, "done when": ""})
        self.assertEqual(record["defer_reason"], "unsupported criteria")
        self.assertEqual(server.requests, [])

    def test_extra_options_and_malformed_distributions_are_visible(self):
        for answer in (choice({**SATISFIED, "other": 0}), choice({**SATISFIED, "satisfied": 0.6})):
            with self.subTest(answer=answer), FakeJudge(answers={"done_1": answer}) as server:
                record = score("typed", server.url)
                self.assertEqual(record["error"], "malformed response")
                self.assertIsNone(record["risk_score"])

    def test_private_server_error_is_absent_in_records_and_display(self):
        sentinel = "PRIVATE_SENTINEL_124"
        for status, category in ((503, "HTTP error"), (200, "malformed response")):
            with self.subTest(status=status), FakeJudge() as server:
                server.respond = lambda body: (status, {}, sentinel.encode())
                for profile in judge.PROFILES:
                    record = score(profile, server.url)
                    self.assertEqual((record["error"], record["defer_reason"]), (category, category))
                    self.assertNotIn(sentinel, json.dumps(record))
                    self.assertNotIn(sentinel, "\n".join(judge.result_lines(record, "phase")))

    def test_live_scoring_rejects_nonlocal_endpoints_for_all_profiles(self):
        with patch.object(judge, "_open") as opener:
            for profile in judge.PROFILES:
                with self.subTest(profile=profile):
                    record = score(profile, "http://judge.example:11434")
                    self.assertEqual(record["error"], "nonlocal endpoint")
                    self.assertEqual(record["defer_reason"], "nonlocal endpoint")
                    self.assertIsNone(record["risk_score"])
        opener.assert_not_called()

    def test_malformed_loopback_endpoint_is_a_sanitized_deferral(self):
        for endpoint in ("http://127.0.0.1:private-port", "http://[::1", "http://localhost:99999"):
            with patch.object(judge, "_open") as opener:
                for profile in judge.PROFILES:
                    with self.subTest(endpoint=endpoint, profile=profile):
                        record = score(profile, endpoint)
                        self.assertEqual(record["error"], "invalid endpoint")
                        self.assertEqual(record["defer_reason"], "invalid endpoint")
                        self.assertIsNone(record["risk_score"])
                        output = json.dumps(record) + "\n".join(judge.result_lines(record, "phase"))
                        self.assertNotIn(endpoint, output)
                opener.assert_not_called()

    def test_endpoint_path_requires_valid_uri_encoding(self):
        malformed = ("/café", "/caf%C3%A", "/private%ZZ", "/x%/y", "/has space",
                     "/x\x7f", "/x\r\ny", "/{}|", "/path?", "/path#")
        with FakeJudge() as server:
            for suffix in malformed:
                for profile in judge.PROFILES:
                    with self.subTest(suffix=suffix, profile=profile):
                        record = score(profile, server.url + suffix)
                        self.assertEqual(record["error"], "invalid endpoint")
                        self.assertEqual(record["defer_reason"], "invalid endpoint")
                        self.assertNotIn(server.url, json.dumps(record))
            self.assertEqual(server.requests, [])
            encoded = score("typed", server.url + "/caf%C3%A9")
        self.assertEqual(encoded["error"], "HTTP error")  # The fixture serves its root only.
        request, = server.requests
        self.assertEqual(request["path"], "/caf%C3%A9/v1/systemone")

    def test_deadline_stops_a_trickling_response(self):
        stopping = threading.Event()
        started_stream = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Length", "200")
                self.end_headers()
                try:
                    while not stopping.is_set():
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        started_stream.set()
                        if stopping.wait(0.015):
                            break
                except OSError:
                    pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                start = time.monotonic()
                record = score("typed", url, config=fixtures.judge_config(url, timeout=0.4))
                elapsed = time.monotonic() - start
            finally:
                stopping.set()
                server.shutdown()
                thread.join()
        self.assertTrue(started_stream.is_set())
        self.assertLess(elapsed, 1.2)
        self.assertEqual(record["defer_reason"], "timeout")

    def test_tls_handshake_uses_budget_remaining_after_tcp(self):
        connect = socket.create_connection
        wrap = ssl.SSLContext.wrap_socket
        handshake_timeouts = []

        def slow_tcp(address, timeout):
            time.sleep(0.3)
            return connect(address, timeout)

        def observe_handshake(context, transport, *args, **kwargs):
            handshake_timeouts.append(transport.gettimeout())
            return wrap(context, transport, *args, **kwargs)

        # A listening socket completes TCP but leaves the TLS client waiting.
        with socket.create_server(("127.0.0.1", 0)) as server:
            url = f"https://127.0.0.1:{server.getsockname()[1]}"
            with patch.object(socket, "create_connection", side_effect=slow_tcp):
                with patch.object(ssl.SSLContext, "wrap_socket", new=observe_handshake):
                    started = time.monotonic()
                    record = score("typed", url, config=fixtures.judge_config(url, timeout=0.65))
                    elapsed = time.monotonic() - started
        remaining, = handshake_timeouts
        self.assertLessEqual(remaining, 0.35)
        self.assertLess(elapsed, 0.9)
        self.assertEqual(record["defer_reason"], "timeout")

    def test_reports_pair_typed_and_legacy_results_without_accept_probability(self):
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            typed = score("typed", server.url)
        baseline = fixtures.judge_line("b" * 40, 0.7)
        records = [typed, fixtures.review_line(SHA, "fail"),
                   baseline, fixtures.review_line("b" * 40, "pass")]
        self.assertTrue(judge.readable_record(typed))
        self.assertTrue(judge.readable_record(baseline))
        data = judge.report_data([("neb", "phase", records, None)])
        self.assertEqual(data["counts"]["typed"], 1)
        self.assertEqual(data["counts"]["judged"], 1)
        pair, = data["typed"]
        self.assertEqual((pair["risk_score"], pair["review_verdict"]), (0.15, "fail"))
        self.assertNotIn("p_accept", pair)
        self.assertIn("typed risk=0.15, reviewer fail", "\n".join(judge.report_lines(data)))

    def test_same_sha_review_pairs_latest_prior_judgement_per_profile_in_either_order(self):
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            typed = score("typed", server.url)
            compact = score("typed_compact", server.url)
        baseline = fixtures.judge_line(SHA, 0.7)
        review = fixtures.review_line(SHA, "fail")
        newer_baseline = fixtures.judge_line(SHA, 0.01)
        for ordering in ([baseline, compact, typed], [typed, baseline, compact]):
            with self.subTest(order=[r.get("profile", "legacy baseline") for r in ordering]):
                records = [{**typed, "risk_score": 0.99}, *ordering, review, newer_baseline]
                pairs = judge.pair_reviews(records)
                self.assertEqual(len(pairs), 3)
                self.assertTrue(all(r is review for r, _ in pairs))
                self.assertEqual({j.get("profile", "baseline"): j for _, j in pairs},
                                 {"baseline": baseline, "typed": typed, "typed_compact": compact})
                data = judge.report_data([("neb", "phase", records, None)])
                self.assertEqual(data["counts"], {"reviews": 1, "judged": 1, "unavailable": 0,
                                                  "not_judged": 0, "typed": 2})
                self.assertEqual(data["matrix"]["decision"]["table"]["pass"]["fail"], 1)
                self.assertEqual([(p["profile"], p["risk_score"]) for p in data["typed"]],
                                 [("typed", 0.15), ("typed_compact", 0.15)])


class TemplateTests(unittest.TestCase):
    def test_typed_profiles_use_criterion_v2(self):
        self.assertEqual(judge.TEMPLATE_VERSIONS["typed"], "criterion-v2")
        self.assertEqual(judge.TEMPLATE_VERSIONS["typed_compact"], "criterion-v2")
        questions = judge._typed_questions(FIXED_ITEMS)
        self.assertEqual([q.id for q in questions], [f"done_{i}" for i in range(1, 9)])
        for q in questions:
            self.assertEqual(q.type, "choice")
            self.assertEqual(list(q.criteria), ["satisfied", "violated", "insufficient_evidence"])

    def test_each_criterion_appears_exactly_once(self):
        self.assertEqual(len(set(FIXED_ITEMS)), 8)
        for profile in judge.TYPED_PROFILES:
            rendered, _, _ = fixed_input(profile)
            body = json.loads(rendered)
            for n, item in enumerate(FIXED_ITEMS, 1):
                with self.subTest(profile=profile, criterion=n):
                    self.assertEqual(rendered.count(item), 1)
                    self.assertEqual(rendered.count(f"SENTINEL_{n:02d}"), 1)
                    self.assertIn(item, body["questions"][f"done_{n}"]["instructions"])

    def test_fixed_input_size_and_unit_match_score_review(self):
        url = "http://judge.example:11434"   # nonlocal: scored without a request
        configs = {"defaults": None,
                   "configured": fixtures.judge_config(url, max_chars=9000, max_input_tokens=7000,
                                                       count_input_tokens=len)}
        expected_units = {"typed": "characters", "typed_compact": "utf8_byte_token_estimate"}
        for name, config in configs.items():
            for profile in judge.TYPED_PROFILES:
                with self.subTest(config=name, profile=profile):
                    rendered, size, unit = fixed_input(profile, config=config)
                    record = judge.score_review(
                        config or fixtures.judge_config(url),
                        fixtures.spec_phase(FIXED["spec"]["done when"]), FIXED["spec"], FIXED["facts"],
                        None, "", None, FIXED["sha"], profile=profile)
                    self.assertEqual((size, unit), (record["budget"]["rendered_input"],
                                                    record["budget"]["unit"]))
                    self.assertEqual(digest(rendered), record["evidence_digest"])
                    if config is None:
                        self.assertEqual(unit, expected_units[profile])
                    elif profile == "typed_compact":
                        self.assertEqual((size, unit), (len(rendered), "tokenizer"))

    def test_guidance_and_option_meanings_are_stated_once(self):
        for profile in judge.TYPED_PROFILES:
            rendered, _, _ = fixed_input(profile)
            body = json.loads(rendered)
            with self.subTest(profile=profile):
                self.assertEqual(rendered.count(GUIDANCE), 1)
                self.assertIn(GUIDANCE, body["state"])
                for option, meaning in judge.TYPED_MEANINGS.items():
                    self.assertEqual(body["state"].count(f"- {option}: {meaning}"), 1)
                for q in body["questions"].values():
                    self.assertNotIn(GUIDANCE, q["instructions"])
                    self.assertEqual(list(q["criteria"]), list(judge.TYPED_MEANINGS))
                    self.assertLessEqual(sum(map(len, q["criteria"].values())), 120)
        for q in judge._typed_questions(FIXED_ITEMS):
            self.assertLessEqual(sum(len(v) for v in q.criteria.values()), 120)
        v1, _, _ = fixed_input("typed", "criterion-v1")
        self.assertEqual(v1.count(GUIDANCE), len(FIXED_ITEMS))

    def test_criterion_v2_fixed_input_is_at_least_40_percent_smaller(self):
        self.assertTrue(all(280 <= len(item) <= 360 for item in FIXED_ITEMS))
        self.assertAlmostEqual(len(FIXED["spec"]["goal"]), 600, delta=60)
        self.assertAlmostEqual(len(FIXED["spec"]["out of scope"]), 300, delta=30)
        self.assertNotIn("check_results", FIXED["facts"])
        for profile in judge.TYPED_PROFILES:
            with self.subTest(profile=profile):
                _, old, _ = fixed_input(profile, "criterion-v1")
                _, new, _ = fixed_input(profile)
                self.assertLessEqual(new, old * 0.6)

    def test_criterion_v1_reproduces_the_base_branch_render(self):
        for profile in judge.TYPED_PROFILES:
            with self.subTest(profile=profile):
                expected = FIXTURE["criterion_v1"][profile]
                rendered, size, unit = fixed_input(profile, "criterion-v1")
                self.assertEqual(digest(rendered), expected["evidence_digest"])
                self.assertEqual((size, unit), (expected["rendered_input"], expected["unit"]))


class BaselineFixtureTests(unittest.TestCase):
    """Runs unchanged against the base branch, where the fixture was generated."""

    def test_baseline_record_matches_the_base_branch(self):
        with FakeJudge(**FIXTURE["fake_judge"]) as server:
            config = judge.JudgeConfig(url=server.url, **FIXTURE["config"])
            record = judge.score_review(config, FIXED["phase"], FIXED["spec"], FIXED["facts"],
                                        FIXED["proof"], FIXED["diff"], FIXED["notes"], FIXED["sha"],
                                        profile="baseline")
        for key in ("at", "latency_ms"):
            del record[key]
        self.assertEqual(record, FIXTURE["baseline"]["record"])


class CandidateEntryPointTests(fixtures.Fixture):
    def test_cli_explicit_selection_and_default(self):
        self.write_nebula([fixtures.phase("a")])
        code, out = self.run_cli("start", "demo", "a")
        self.assertEqual(code, 0, out)
        sha = self.commit_in(Path(json.loads(out)["worktree"]), "feature.py", "FEATURE = 1\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)
        with FakeJudge(answers={"verdict": choice({"accept": 0.8, "redo": 0.15, "stop": 0.05})},
                       defaults={"noul": noul(0.9)}) as server:
            with patch.dict(os.environ, {"QUASAR_JUDGE_URL": server.url,
                                         "QUASAR_JUDGE_PROFILE": "typed"}):
                code, out = self.run_cli("judge", "demo", "a", sha)
                self.assertEqual(code, 0, out)
                self.assertIn("p(accept)=0.80", out)
                server.answers["done_1"] = choice(SATISFIED)
                code, out = self.run_cli("judge", "demo", "a", sha, "--profile", "typed")
                self.assertEqual(code, 0, out)
                self.assertIn("typed risk=0.15", out)
                with self.assertRaises(SystemExit) as exc:
                    self.run_cli("judge", "demo", "a", sha, "--profile", "unknown")
                self.assertEqual(exc.exception.code, 2)
        self.assertEqual(len(server.requests), 2)

    def test_cli_scores_command_from_configured_check_at_candidate_sha(self):
        command = "test -f feature.py"
        nebula = self.write_nebula([fixtures.phase("a", checks=[command],
                                                 done=f"- `{command}` passes.",
                                                 proof=["echo proof-only"])])
        code, out = self.run_cli("start", "demo", "a")
        self.assertEqual(code, 0, out)
        worktree = Path(json.loads(out)["worktree"])
        sha = self.commit_in(worktree, "feature.py", "FEATURE = 1\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)
        self.assertNotIn(command, (nebula / "proofs" / "a.md").read_text())
        newer = self.commit_in(worktree, "next.py", "NEXT = 2\n")
        with FakeJudge(answers={"done_1": choice(INSUFFICIENT)}) as server:
            with patch.dict(os.environ, {"QUASAR_JUDGE_URL": server.url}):
                code, out = self.run_cli("judge", "demo", "a", sha, "--profile", "typed")
                self.assertEqual(code, 0, out)
                self.assertIn("typed risk=0.00", out)
                (nebula / "proofs" / "a.md").unlink()
                for profile in judge.TYPED_PROFILES:
                    code, out = self.run_cli("judge", "demo", "a", sha, "--profile", profile)
                    self.assertEqual(code, 0, out)
                    self.assertIn(f"{profile} risk=0.00", out)
                code, out = self.run_cli("judge", "demo", "a", newer, "--profile", "typed")
                self.assertEqual(code, 0, out)
                self.assertIn("defer (missing required evidence)", out)

    def test_fenced_proof_output_cannot_supply_an_objective_command_result(self):
        command = "never-executed"
        proof_command = "printf '%s\\n' '````' '## `never-executed`' 'exit 0' '````text'"
        nebula = self.write_nebula([fixtures.phase("a", done=f"- `{command}` passes.",
                                                 proof=[proof_command])])
        code, out = self.run_cli("start", "demo", "a")
        self.assertEqual(code, 0, out)
        worktree = Path(json.loads(out)["worktree"])
        sha = self.commit_in(worktree, "feature.py", "FEATURE = 1\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)
        captured = (nebula / "proofs" / "a.md").read_text()
        self.assertIn("\n````\n## `never-executed`\nexit 0\n````text\n", captured)
        with FakeJudge(answers={"done_1": choice(VIOLATED)}) as server:
            with patch.dict(os.environ, {"QUASAR_JUDGE_URL": server.url}):
                for profile in judge.TYPED_PROFILES:
                    code, out = self.run_cli("judge", "demo", "a", sha, "--profile", profile)
                    self.assertEqual(code, 0, out)
                    self.assertIn(f"{profile} risk=0.80", out)
                    record = json.loads((nebula / "judgements" / "a.jsonl").read_text().splitlines()[-1])
                    self.assertEqual(record["objective_criteria"], {})
                    self.assertNotIn(command, record["facts"]["check_results"]["commands"])

    def test_typed_cli_excludes_modified_proof_and_its_facts_at_the_checked_sha(self):
        command = "echo rotation-receipt"
        nebula = self.write_nebula([fixtures.phase("a", done=f"- `{command}` passes.",
                                                 proof=[command])])
        code, out = self.run_cli("start", "demo", "a")
        self.assertEqual(code, 0, out)
        worktree = Path(json.loads(out)["worktree"])
        sha = self.commit_in(worktree, "feature.py", "FEATURE = 1\n")
        code, out = self.run_cli("check", "demo", "a")
        self.assertEqual(code, 0, out)
        proof_path = nebula / "proofs" / "a.md"
        verified = proof_path.read_text()
        self.assertIn(f"Commit: `{sha}`", verified)
        sentinel = "PRIVATE_EDITED_PROOF_113"
        tampered = verified.replace("\nrotation-receipt\n", f"\n{sentinel}\n")
        self.assertNotEqual(verified, tampered)
        self.assertIn(f"Commit: `{sha}`", tampered)
        with FakeJudge(answers={"done_1": choice(SATISFIED)}) as server:
            with patch.dict(os.environ, {"QUASAR_JUDGE_URL": server.url}):
                for profile in judge.TYPED_PROFILES:
                    with self.subTest(profile=profile):
                        proof_path.write_text(verified)
                        code, out = self.run_cli("judge", "demo", "a", sha, "--profile", profile)
                        self.assertEqual(code, 0, out)
                        self.assertIn(f"{profile} risk=0.15", out)
                        state = server.requests[-1]["body"]["state"]
                        self.assertIn("\nrotation-receipt\n", state)
                        self.assertIn("a proof was captured by `quasar.py check`: yes", state)

                        proof_path.write_text(tampered)
                        code, out = self.run_cli("judge", "demo", "a", sha, "--profile", profile)
                        self.assertEqual(code, 0, out)
                        self.assertIn("defer (missing required evidence)", out)
                        state = server.requests[-1]["body"]["state"]
                        self.assertNotIn(sentinel, state)
                        self.assertIn("a proof was captured by `quasar.py check`: no", state)
                        self.assertIn("commit the proof was captured at: none", state)
                        self.assertIn("commands in the proof: 0", state)
                        record = json.loads((nebula / "judgements" / "a.jsonl").read_text().splitlines()[-1])
                        self.assertEqual(record["objective_criteria"], {})
                        self.assertEqual(record["missing_criteria"], ["done_1"])
                        self.assertEqual(record["criteria"]["done_1"], SATISFIED)
                        self.assertIsNone(record["risk_score"])
                        facts = record["facts"]
                        self.assertTrue(facts["is_checked_sha"])
                        self.assertFalse(facts["proof_captured"])
                        self.assertIsNone(facts["proof_sha"])
                        self.assertEqual(facts["proof_commands"], 0)

    def test_run_skill_command_opt_in(self):
        skill = (fixtures.ROOT / "skills" / "run" / "SKILL.md").read_text()
        command, = re.findall(r"`(quasar judge <name> <phase> <sha> [^`]+)`", skill)
        command = command.replace("<name>", "demo").replace("<phase>", "a").replace(
            "<sha>", SHA).replace("<scratch>", "scratch")
        # The function verifies the actual argument vector assembled by the skill.
        program = 'quasar() { test "$#" = 8 && test "$7" = --profile && test "$8" = "$EXPECTED"; }; '
        for selected in ("", "typed_compact"):
            subprocess.run(["sh", "-c", program + command.split(" > ", 1)[0]],
                           env={**os.environ, "QUASAR_JUDGE_PROFILE": selected,
                                "EXPECTED": selected or "baseline"},
                           timeout=5, check=True)


def proof():
    with FakeJudge(answers={"done_1": choice(SATISFIED),
                            "verdict": choice({"accept": 0.8, "redo": 0.15, "stop": 0.05})},
                   defaults={"noul": noul(0.9)}) as server:
        typed = score("typed_compact", server.url)
        unrelated = score("typed_compact", server.url, diff=UNRELATED_HUNK + DIFF)
        missing = score("typed", server.url, proof=None,
                        spec={**SPEC, "done when": "- Proof shows the key rotation."})
        del server.answers["done_1"]
        baseline = score("baseline", server.url)
    assert typed["risk_score"] == 0.15 and typed["defer_reason"] is None
    assert missing["defer_reason"] == "missing required evidence" and missing["risk_score"] is None
    assert baseline["decision"] == "pass" and baseline["verdict"]["accept"] == 0.8
    assert unrelated["budget"]["omissions"]["diff"] == 1
    assert unrelated["budget"]["affected_criteria"] == []
    assert unrelated["risk_score"] == 0.15 and unrelated["defer_reason"] is None
    assert len(server.requests) == 4
    print("typed risk=0.15")
    print("typed_compact unrelated hunk omitted: affected=[] risk=0.15")
    print("typed defer=missing required evidence")
    print("baseline pass p(accept)=0.80")

    with FakeJudge(**FIXTURE["fake_judge"]) as server:
        record = judge.score_review(judge.JudgeConfig(url=server.url, **FIXTURE["config"]),
                                    FIXED["phase"], FIXED["spec"], FIXED["facts"], FIXED["proof"],
                                    FIXED["diff"], FIXED["notes"], FIXED["sha"], profile="baseline")
    assert {k: v for k, v in record.items() if k not in ("at", "latency_ms")} == FIXTURE["baseline"]["record"]
    print("baseline record matches the base branch fixture")

    print(f"synthetic fixture: {len(FIXED_ITEMS)} criteria, no proof, diff or report")
    for profile in judge.TYPED_PROFILES:
        old_text, old, unit = fixed_input(profile, "criterion-v1")
        new_text, new, new_unit = fixed_input(profile)
        expected = FIXTURE["criterion_v1"][profile]
        assert unit == new_unit == expected["unit"]
        assert (digest(old_text), old) == (expected["evidence_digest"], expected["rendered_input"])
        assert all(new_text.count(item) == 1 for item in FIXED_ITEMS)
        assert new_text.count(GUIDANCE) == 1
        assert new <= old * 0.6
        print(f"{profile} fixed input ({unit}): criterion-v1 {old} "
              f"(matches base branch), criterion-v2 {new}, {1 - new / old:.0%} smaller")
    options = max(sum(map(len, q.criteria.values())) for q in judge._typed_questions(FIXED_ITEMS))
    assert options <= 120
    print(f"criterion-v2: each criterion once, guidance once, option definitions {options} characters per question")


if __name__ == "__main__":
    if sys.argv[1:] == ["--proof"]:
        proof()
    else:
        unittest.main()
