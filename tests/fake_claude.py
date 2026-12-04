#!/usr/bin/env python3
"""A fake `claude -p --output-format json` for skilleval tests. Never calls a model.

It reads its arguments and the prompt on stdin, and prints the JSON object the real
CLI prints: {"type": "result", "result": str, "is_error": bool, "total_cost_usd": float}
plus "structured_output" when --json-schema is given.

What it answers is chosen by the top-level property of the --json-schema:

- "atoms" (the atomizer). Schema:
    {"atoms": [{"kind": "proposition" | "contract", "lines": [first, last],
                "question": str, "answer": str}]}
  The fake reads the numbered skill lines from the prompt ("   7 | text") and the
  requested count ("about N atoms"), and makes one atom per content line, evenly
  spread, in reverse file order. The first atom's question contains its answer, so
  the leak check drops it. Two malformed atoms follow: one with an unknown kind and
  one whose line range runs past the end of the file.
- "leaks" (the leak check, one call per atom or scenario). Schema:
    {"leaks": bool, "reason": str}
  For an atom the prompt holds "Question: ..." and "Expected answer: ..." lines;
  for a scenario it holds "Situation: ..." and "Required action: ..." lines. The
  fake says it leaks when the question or situation contains the answer or action
  (case ignored).
- "situation" (the scenario writer, one call per atom). Schema:
    {"situation": str | null, "action": str | null}
  The prompt holds "Question: ..." and "Answer: ..." lines. The action is the
  answer. When the question names a rule number N ("rule number N"), the situation
  is "You are partway through the work and reach step N."; both fields are null
  when N is a multiple of 7 (no honest scenario), and the situation ends with
  "; <answer>" when the answer holds a backtick, so the leak check drops it.

- "strict" (the probe's judge, one call per answer). Schema:
    {"lenient": bool, "strict": bool, "reason": str}
  The prompt holds "Question: ...", "Expected answer: ..." and "Given answer: ..."
  lines, or for a scenario "Situation: ...", "Required action: ..." and
  "Given action: ...". The verdicts are a fixed function of the question or
  situation and of the arm the given answer came from (see below), so different
  atoms get different outcomes and lenient passes whenever strict does.

With no --json-schema the call is the probe's answerer. It answers
"[with skill] ..." when its --system-prompt holds a "<skill>" block, else
"[without skill] ...", followed by the question from stdin, or for a scenario
(stdin ends "What do you do next?") by "next: " and the situation's first line.

Later phases add their own schemas here by their top-level property.

Environment:
- FAKE_CLAUDE_LOG: a file to append one JSON line per invocation to, so tests can
  count calls and check how they were run:
  {"argv": [...], "stdin": str, "cwd_in_git": bool, "cwd_is_temp": bool,
   "auto_memory_disabled": bool}. cwd_in_git: `git rev-parse --is-inside-work-tree`
  succeeds in the cwd. cwd_is_temp: the cwd is under tempfile.gettempdir() or /tmp,
  symlinks resolved. auto_memory_disabled: CLAUDE_CODE_DISABLE_AUTO_MEMORY is "1".
- FAKE_CLAUDE_MODE: make the call fail. "exit" exits 3, "garbage" prints non-JSON,
  "is_error" reports is_error: true, "no_structured" omits structured_output,
  "sleep" sleeps 30 seconds before answering, "bad_judge" makes the judge reply
  {"lenient": "yes", "reason": ...} (a wrong type and no "strict"), "no_atoms" makes
  the atomizer reply {"items": []} (no "atoms" list), "bad_leak" makes the leak
  check reply {"leaks": "no", "reason": ...} (not a boolean), and "cite" makes the
  answerer end every answer with " According to the skill, see the instructions
  in <skill>." (an answer that reveals its source, for redaction).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

COST = 0.0125


def flag(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


def atomize(prompt: str) -> dict:
    lines = [(int(n), text.strip()) for n, text in re.findall(r"^\s*(\d+) \| (.*)$", prompt, re.M)]
    content = [(n, t) for n, t in lines if t and t != "---" and not t.startswith("#")]
    m = re.search(r"about (\d+) atoms", prompt)
    count = min(int(m.group(1)) if m else 25, len(content))
    picked = [content[i * len(content) // count] for i in range(count)] if count else []
    atoms = []
    for i, (n, text) in enumerate(picked):
        answer = text.lstrip("-0123456789. ").strip()
        atoms.append({
            "kind": "contract" if "`" in text else "proposition",
            "lines": [n, n],
            "question": f"Is it true that {answer}?" if i == 0 else f"What is the rule number {n}?",
            "answer": answer,
        })
    atoms.reverse()
    last = lines[-1][0] if lines else 1
    atoms.append({"kind": "opinion", "lines": [1, 1], "question": "What is best?", "answer": "Tea."})
    atoms.append({"kind": "proposition", "lines": [1, last + 5],
                  "question": "What is outside the file?", "answer": "Nothing."})
    return {"atoms": atoms}


def leaks(prompt: str) -> dict:
    q = re.search(r"^(?:Question|Situation): (.*)$", prompt, re.M)
    a = re.search(r"^(?:Expected answer|Required action): (.*)$", prompt, re.M)
    leak = bool(q and a and a.group(1).strip().lower() in q.group(1).lower())
    return {"leaks": leak, "reason": "the question contains the answer" if leak else "it does not"}


def scenario(prompt: str) -> dict:
    q = re.search(r"^Question: (.*)$", prompt, re.M)
    a = re.search(r"^Answer: (.*)$", prompt, re.M)
    n = re.search(r"rule number (\d+)", q.group(1) if q else "")
    step = int(n.group(1)) if n else 1
    action = a.group(1).strip() if a else "carry on"
    if step % 7 == 0:
        return {"situation": None, "action": None}
    situation = f"You are partway through the work and reach step {step}."
    if "`" in action:
        situation = f"{situation[:-1]}; {action}"
    return {"situation": situation, "action": action}


def answer(system: str, prompt: str, mode: str) -> str:
    arm = "with" if "<skill>" in system else "without"
    text = prompt.strip()
    if text.endswith("What do you do next?"):
        text = "next: " + text.splitlines()[0]
    cite = " According to the skill, see the instructions in <skill>." if mode == "cite" else ""
    return f"[{arm} skill] {text}{cite}"


def judge(prompt: str, mode: str) -> dict:
    if mode == "bad_judge":
        return {"lenient": "yes", "reason": "malformed on purpose"}
    q = re.search(r"^(?:Question|Situation): (.*)$", prompt, re.M)
    given = re.search(r"^Given (?:answer|action): (.*)$", prompt, re.M)
    with_skill = bool(given and given.group(1).startswith("[with skill]"))
    h = hashlib.sha256((q.group(1) if q else "").encode()).digest()[0]
    strict = bool(h >> (1 if with_skill else 0) & 1)
    lenient = strict or bool(h >> 2 & 1)
    return {"lenient": lenient, "strict": strict,
            "reason": f"fake verdict for the {'with' if with_skill else 'without'}-skill arm"}


def cwd_in_git() -> bool:
    proc = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], capture_output=True,
                          text=True, stdin=subprocess.DEVNULL)
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def cwd_is_temp() -> bool:
    cwd = os.path.realpath(os.getcwd())
    for root in (tempfile.gettempdir(), "/tmp"):
        root = os.path.realpath(root)
        if os.path.commonpath([cwd, root]) == root:
            return True
    return False


def main() -> int:
    argv = sys.argv[1:]
    prompt = sys.stdin.read()
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps({"argv": argv, "stdin": prompt, "cwd_in_git": cwd_in_git(),
                                "cwd_is_temp": cwd_is_temp(),
                                "auto_memory_disabled": os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY") == "1"})
                    + "\n")
    mode = os.environ.get("FAKE_CLAUDE_MODE", "")
    if mode == "exit":
        print("fake failure", file=sys.stderr)
        return 3
    if mode == "garbage":
        print("this is not json")
        return 0
    if mode == "sleep":
        time.sleep(30)
    out = {"type": "result", "result": "", "is_error": mode == "is_error", "total_cost_usd": COST}
    raw = flag(argv, "--json-schema")
    if raw is not None and mode != "no_structured":
        props = json.loads(raw).get("properties", {})
        if "atoms" in props:
            data = {"items": []} if mode == "no_atoms" else atomize(prompt)
        elif "situation" in props:
            data = scenario(prompt)
        elif "leaks" in props:
            data = {"leaks": "no", "reason": "malformed on purpose"} if mode == "bad_leak" else leaks(prompt)
        elif "strict" in props:
            data = judge(prompt, mode)
        else:
            data = {}
        out["structured_output"] = data
        out["result"] = json.dumps(data)
    elif raw is None:
        out["result"] = answer(flag(argv, "--system-prompt") or "", prompt, mode)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
