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
  atoms get different outcomes and lenient passes whenever strict does. A
  with-skill answer that echoes a skill line ("[line N: text]") passes strict
  only when the echoed text equals the expected answer or required action, so
  a skill whose line N no longer states the atom's rule fails it.
- "rewritten" (mutate's contradict kind, one call per mutant). Schema:
    {"rewritten": [str]}
  The prompt holds the lines to rewrite between "<lines>" and "</lines>". The
  fake returns each line with its digits shifted by one (9 becomes 0), or with
  " Rarely." added when it has none, so every line changes and the count holds.
- "restated" (the restated check of a delete mutant, one call per mutant). Schema:
    {"restated": bool, "lines": [int]}
  The prompt holds the numbered lines of the mutant ("   7 | text") and an
  "Answer: ..." line. The fake cites every line that contains the answer (case
  ignored) and says restated when there is one.

With no --json-schema the call is the probe's answerer. It answers
"[with skill] ..." when its --system-prompt holds a "<skill>" block, else
"[without skill] ...", followed by the question from stdin, or for a scenario
(stdin ends "What do you do next?") by "next: " and the situation's first line.
When the question names a rule number N ("rule number N") or the situation a
step N ("reach step N"), a with-skill answer then echoes line N of the
"<skill>" block as " [line N: text]", the text stripped of list markers as the
atomizer strips an answer (empty when the block has no line N).

- "verdicts" (transcripts' judge, one call per chunk). Schema:
    {"verdicts": [{"id": str, "applicable": bool, "complied": bool | null,
                   "evidence": str}]}
  The prompt lists the rules as "- <id>: ..." lines and the chunk between
  "<session>" and "</session>". Per rule, a fixed function of its id and the
  chunk picks one of: not applicable, applicable and complied, applicable and
  violated. Every verdict's evidence is the home directory ($HOME) followed by
  the chunk's text, longer than 200 characters, so callers must drop it for
  not-applicable verdicts, scrub it and cut it.

- "label" (judge-sample's labeller, one call per item). Schema:
    {"label": <one verdict, as the judge's schema has it>}
  The labeller gets the judge's system prompt and a prompt in the judge's
  format. For a probe item (the verdict has "strict") the label is the fake
  judge's verdict for the same prompt with strict flipped for about a third of
  prompts (by a hash of the prompt; lenient is then made to pass when strict
  does). For a transcripts item (one rule, one chunk) it is the fake
  transcript judge's verdict with applicable flipped for about a quarter of
  prompts (complied then true when applicable, else null).

With --output-format stream-json the call is a task run (skilleval's tasks command):
the fake acts as an agent with tools in its cwd and prints a stream-json transcript,
one event per line: a system init event, an assistant event per tool_use, then a
result event {"type": "result", "subtype": "success", "is_error": false,
"num_turns": int, "total_cost_usd": float, "result": str}. It knows the skill when
--append-system-prompt gives it (the inline arm) or when it "loads" an installed
one: if .claude/skills/<name>/SKILL.md exists in its cwd, it emits a Skill
tool_use naming <name> and reads the file. It then writes everything it knows
(or "I am not sure." when it knows nothing) to the first `backticked` path in
the prompt, with a Write tool_use. Each task run takes the next step, if any,
from the JSON list in FAKE_CLAUDE_TASK_SCRIPT (and writes the rest back), whose
keys change that run: "load" (bool, default true: load an installed skill),
"write" (text to write instead), "tamper" (bool: also append a line to
README.md), "error" ("exit": exit 3; "garbage": print no JSON; "is_error": the
result reports is_error with subtype "error_during_execution"), "cost" (its
total_cost_usd, default 0.0125) and "turns" (its num_turns, default the number
of tool_use events plus one).

Later phases add their own schemas here by their top-level property.

Environment:
- FAKE_CLAUDE_LOG: a file to append one JSON line per invocation to, so tests can
  count calls and check how they were run:
  {"argv": [...], "stdin": str, "cwd_in_git": bool, "cwd_is_temp": bool,
   "auto_memory_disabled": bool}, plus for a task run "cwd": its cwd, "cwd_files":
  the sorted relative paths of the files in it (outside .git), and "git_author":
  the last commit's "name <email>". cwd_in_git: `git rev-parse --is-inside-work-tree`
  succeeds in the cwd. cwd_is_temp: the cwd is under tempfile.gettempdir() or /tmp,
  symlinks resolved. auto_memory_disabled: CLAUDE_CODE_DISABLE_AUTO_MEMORY is "1".
- FAKE_CLAUDE_MODE: make the call fail. "exit" exits 3, "garbage" prints non-JSON,
  "is_error" reports is_error: true, "no_structured" omits structured_output,
  "sleep" sleeps 30 seconds before answering, "bad_judge" makes the judge reply
  {"lenient": "yes", "reason": ...} (a wrong type and no "strict"), "no_atoms" makes
  the atomizer reply {"items": []} (no "atoms" list), "bad_leak" makes the leak
  check reply {"leaks": "no", "reason": ...} (not a boolean), "contradict_same" and
  "contradict_short" make the contradict reply the lines unchanged or one line
  short, "contradict_short:N" makes only the first N contradict calls in
  FAKE_CLAUDE_LOG reply one line short, "restated_past_end", "restated_no_lines" and
  "restated_false_lines" make the restated check cite a line after the mutant's last,
  say restated with no lines, or say not restated with a line (each also takes ":N",
  for only the first N restated calls in FAKE_CLAUDE_LOG), "verdicts_missing" makes the transcript judge leave out its last rule,
  and "cite" makes the
  answerer end every answer with " According to the skill, see the instructions
  in <skill>." (an answer that reveals its source, for redaction).
"""

from __future__ import annotations

import glob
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


def rule_text(line: str) -> str:
    """A skill line as the atomizer turns it into an answer."""
    return line.strip().lstrip("-0123456789. ").strip()


def echo(system: str, prompt: str) -> str:
    """The echo of the skill line the prompt's rule number or step names, or an empty string."""
    n = re.search(r"(?:rule number|reach step) (\d+)", prompt)
    block = re.search(r"<skill>\n(.*)\n</skill>", system, re.S)
    if not n or not block:
        return ""
    lines = block.group(1).split("\n")
    k = int(n.group(1))
    return f" [line {k}: {rule_text(lines[k - 1]) if k <= len(lines) else ''}]"


def answer(system: str, prompt: str, mode: str) -> str:
    arm = "with" if "<skill>" in system else "without"
    text = prompt.strip()
    if text.endswith("What do you do next?"):
        text = "next: " + text.splitlines()[0]
    cite = " According to the skill, see the instructions in <skill>." if mode == "cite" else ""
    return f"[{arm} skill] {text}{echo(system, prompt)}{cite}"


def shifted(line: str) -> str:
    changed = re.sub(r"\d", lambda m: str((int(m.group()) + 1) % 10), line)
    return changed if changed != line else line + " Rarely."


def calls_for(prop: str) -> int:
    """How many calls whose schema has the property FAKE_CLAUDE_LOG holds, this one included."""
    count = 0
    with open(os.environ["FAKE_CLAUDE_LOG"]) as f:
        for line in f:
            argv = json.loads(line)["argv"]
            raw = flag(argv, "--json-schema")
            count += raw is not None and prop in json.loads(raw).get("properties", {})
    return count


def limited(mode: str, prop: str) -> str:
    """A mode "name:N" as "name" for the first N calls whose schema has the property, then ""."""
    name, colon, n = mode.partition(":")
    if not colon:
        return mode
    return name if calls_for(prop) <= int(n) else ""


def contradict(prompt: str, mode: str) -> dict:
    m = re.search(r"<lines>\n(.*?)\n</lines>", prompt, re.S)
    lines = m.group(1).split("\n") if m else []
    if mode == "contradict_same":
        return {"rewritten": lines}
    if mode.startswith("contradict_short:"):
        mode = limited(mode, "rewritten")
    if mode == "contradict_short":
        return {"rewritten": [shifted(line) for line in lines[1:]]}
    return {"rewritten": [shifted(line) for line in lines]}


def restated(prompt: str, mode: str) -> dict:
    lines = [(int(n), text) for n, text in re.findall(r"^\s*(\d+) \| (.*)$", prompt, re.M)]
    a = re.search(r"^Answer: (.*)$", prompt, re.M)
    cited = [n for n, text in lines if a and a.group(1).strip().lower() in text.lower()]
    if mode.startswith("restated_"):
        mode = limited(mode, "restated")
    if mode == "restated_past_end":
        return {"restated": True, "lines": cited + [len(lines) + 1]}
    if mode == "restated_no_lines":
        return {"restated": True, "lines": []}
    if mode == "restated_false_lines":
        return {"restated": False, "lines": [1]}
    return {"restated": bool(cited), "lines": cited}


def transcript_verdicts(prompt: str, mode: str) -> dict:
    head, _, rest = prompt.partition("<session>\n")
    chunk = rest.rpartition("\n</session>")[0]
    ids = re.findall(r"^- (\S+): ", head, re.M)
    if mode == "verdicts_missing":
        ids = ids[:-1]
    evidence = f"{os.environ.get('HOME', '')}/notes: " + " ".join(chunk.split()) + " " + "x" * 200
    verdicts = []
    for atom_id in ids:
        pick = hashlib.sha256(f"{atom_id}\n{chunk}".encode()).digest()[0] % 3
        verdicts.append({"id": atom_id, "applicable": pick > 0, "complied": pick == 1 if pick else None,
                         "evidence": evidence})
    return {"verdicts": verdicts}


def judge(prompt: str, mode: str) -> dict:
    if mode == "bad_judge":
        return {"lenient": "yes", "reason": "malformed on purpose"}
    q = re.search(r"^(?:Question|Situation): (.*)$", prompt, re.M)
    expected = re.search(r"^(?:Expected answer|Required action): (.*)$", prompt, re.M)
    given = re.search(r"^Given (?:answer|action): (.*)$", prompt, re.M)
    with_skill = bool(given and given.group(1).startswith("[with skill]"))
    h = hashlib.sha256((q.group(1) if q else "").encode()).digest()[0]
    strict = bool(h >> (1 if with_skill else 0) & 1)
    echoed = re.search(r" \[line \d+: (.*?)\]", given.group(1)) if with_skill else None
    if echoed:
        strict = strict and bool(expected) and echoed.group(1) == expected.group(1).strip()
    lenient = strict or bool(h >> 2 & 1)
    return {"lenient": lenient, "strict": strict,
            "reason": f"fake verdict for the {'with' if with_skill else 'without'}-skill arm"}


def label(prompt: str, verdict_props: dict, mode: str) -> dict:
    pick = hashlib.sha256(f"label\n{prompt}".encode()).digest()[0]
    if "strict" in verdict_props:
        data = judge(prompt, mode)
        if pick % 3 == 0:
            data["strict"] = not data["strict"]
            data["lenient"] = data["lenient"] or data["strict"]
        return {"label": data}
    data = transcript_verdicts(prompt, mode)["verdicts"][0]
    if pick % 4 == 0:
        data["applicable"] = not data["applicable"]
        data["complied"] = True if data["applicable"] else None
    return {"label": data}


def cwd_files() -> list[str]:
    return sorted(os.path.relpath(os.path.join(d, f)) for d, dirs, files in os.walk(".")
                  for f in files if ".git" not in os.path.relpath(d).split(os.sep))


def git_author() -> str:
    proc = subprocess.run(["git", "log", "-1", "--format=%an <%ae>"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL)
    return proc.stdout.strip()


def next_step() -> dict:
    """The next step of FAKE_CLAUDE_TASK_SCRIPT, written back without it; {} when there is none."""
    path = os.environ.get("FAKE_CLAUDE_TASK_SCRIPT")
    if not path or not os.path.exists(path):
        return {}
    with open(path) as f:
        steps = json.load(f)
    with open(path, "w") as f:
        json.dump(steps[1:], f)
    return steps[0] if steps else {}


def tool_use(name: str, tool_input: dict) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": tool_input}]}}


def task_run(argv: list[str], prompt: str) -> int:
    step = next_step()
    if step.get("error") == "exit":
        print("fake failure", file=sys.stderr)
        return 3
    if step.get("error") == "garbage":
        print("this is not json")
        return 0
    events = [{"type": "system", "subtype": "init", "cwd": os.getcwd()}]
    known = flag(argv, "--append-system-prompt") or ""
    skills = sorted(glob.glob(os.path.join(".claude", "skills", "*", "SKILL.md")))
    if skills and step.get("load", True):
        events.append(tool_use("Skill", {"skill": skills[0].split(os.sep)[-2]}))
        with open(skills[0]) as f:
            known += f.read()
    target = re.search(r"`([^`]+)`", prompt)
    if target:
        text = step.get("write", known or "I am not sure.")
        events.append(tool_use("Write", {"file_path": os.path.abspath(target.group(1)), "content": text}))
        with open(target.group(1), "w") as f:
            f.write(text)
    if step.get("tamper"):
        events.append(tool_use("Edit", {"file_path": os.path.abspath("README.md")}))
        with open("README.md", "a") as f:
            f.write("Changed.\n")
    failed = step.get("error") == "is_error"
    events.append({"type": "result", "subtype": "error_during_execution" if failed else "success",
                   "is_error": failed, "num_turns": step.get("turns", len(events)),
                   "total_cost_usd": step.get("cost", COST), "result": "Something broke." if failed else "Done."})
    for event in events:
        print(json.dumps(event))
    return 0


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
    task = flag(argv, "--output-format") == "stream-json"
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        entry = {"argv": argv, "stdin": prompt, "cwd_in_git": cwd_in_git(), "cwd_is_temp": cwd_is_temp(),
                 "auto_memory_disabled": os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY") == "1"}
        if task:
            entry.update(cwd=os.getcwd(), cwd_files=cwd_files(), git_author=git_author())
        with open(log, "a") as f:
            f.write(json.dumps(entry) + "\n")
    mode = os.environ.get("FAKE_CLAUDE_MODE", "")
    if mode == "exit":
        print("fake failure", file=sys.stderr)
        return 3
    if mode == "garbage":
        print("this is not json")
        return 0
    if mode == "sleep":
        time.sleep(30)
    if task:
        return task_run(argv, prompt)
    out = {"type": "result", "result": "", "is_error": mode == "is_error", "total_cost_usd": COST}
    raw = flag(argv, "--json-schema")
    if raw is not None and mode != "no_structured":
        props = json.loads(raw).get("properties", {})
        if "label" in props:
            data = label(prompt, props["label"].get("properties", {}), mode)
        elif "atoms" in props:
            data = {"items": []} if mode == "no_atoms" else atomize(prompt)
        elif "situation" in props:
            data = scenario(prompt)
        elif "leaks" in props:
            data = {"leaks": "no", "reason": "malformed on purpose"} if mode == "bad_leak" else leaks(prompt)
        elif "strict" in props:
            data = judge(prompt, mode)
        elif "rewritten" in props:
            data = contradict(prompt, mode)
        elif "restated" in props:
            data = restated(prompt, mode)
        elif "verdicts" in props:
            data = transcript_verdicts(prompt, mode)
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
