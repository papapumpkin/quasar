#!/usr/bin/env python3
"""Show what `quasar signals` reports about an agent's context, on two made-up transcripts.

Writes a wasteful transcript (a file read twice with the same result, one long command output,
a screenshot) and a lean one (each file read once, short outputs) into the folder given as the
first argument, then prints `ledger.transcript_context()` and the signals agent line for each.
Exits 0 when the wasteful one shows the repeat, the large result and the image and the lean one
shows none of them, and 1 otherwise.

Run: python3 tests/context_signals_demo.py <folder>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import dream_signals  # noqa: E402
import ledger  # noqa: E402
from test_dream_signals import call_line, image_block, request_lines, result_line, usage  # noqa: E402

SOURCE = "def parse(line):\n    return line.split(',')\n" * 400       # about 17k characters
BUILD_LOG = "".join(f"step {i}: compiling module_{i}.py ... ok\n" for i in range(600))
SPEC = "## Goal\nParse the input.\n" * 30


def wasteful() -> list[dict]:
    return (request_lines("r1", "2026-12-07T10:00:00Z", usage(4, 8000, 60000, 900))
            + [call_line("t1", "Read", {"file_path": "src/parser.py"}), result_line("t1", SOURCE),
               call_line("t2", "Bash", {"command": "make build"}), result_line("t2", BUILD_LOG),
               call_line("t3", "Read", {"file_path": "src/parser.py"}), result_line("t3", SOURCE),
               call_line("t4", "Read", {"file_path": "screenshot.png"}), result_line("t4", [image_block()])]
            + request_lines("r2", "2026-12-07T10:09:00Z", usage(2, 3000, 140000, 1100)))


def lean() -> list[dict]:
    return (request_lines("r1", "2026-12-07T10:00:00Z", usage(4, 6000, 20000, 700))
            + [call_line("t1", "Read", {"file_path": "spec.md"}), result_line("t1", SPEC),
               call_line("t2", "Read", {"file_path": "src/parser.py", "offset": 1, "limit": 20}),
               result_line("t2", SOURCE[:860]),
               call_line("t3", "Bash", {"command": "make build 2>&1 | tail -n 3"}),
               result_line("t3", BUILD_LOG.splitlines(keepends=True)[-1])]
            + request_lines("r2", "2026-12-07T10:04:00Z", usage(2, 900, 26000, 800)))


def main(folder: str) -> int:
    contexts = {}
    for name, lines in (("wasteful", wasteful()), ("lean", lean())):
        path = Path(folder) / f"agent-{name}.jsonl"
        path.write_text("".join(json.dumps(x) + "\n" for x in lines))
        c = contexts[name] = ledger.transcript_context(path)
        agent = {"role": "coder", "agent_id": name, "transcript": str(path),
                 "usage": ledger.transcript_usage(path), "context": c}
        print(f"{name}: transcript_context() = {json.dumps(c, sort_keys=True)}")
        print(f"{name}: signals line: - agent {dream_signals._agent_line(agent)}\n")
    w, lean_ = contexts["wasteful"], contexts["lean"]
    checks = {
        "wasteful: one repeated read": (w["repeated"], w["repeated_chars"]) == (1, len(SOURCE)),
        "wasteful: largest result is the build log": (w["largest_chars"], w["largest_tool"]) == (len(BUILD_LOG),
                                                                                                "Bash"),
        "wasteful: one image": w["images"] == 1,
        "lean: no repeats": (lean_["repeated"], lean_["repeated_chars"]) == (0, 0),
        "lean: no result over 1k characters": lean_["largest_chars"] < 1000,
        "lean: no images": lean_["images"] == 0,
    }
    for label, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'} {label}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: context_signals_demo.py <folder>")
    sys.exit(main(sys.argv[1]))
