"""The judge check: the verdicts drawn for labelling, and how often the judge agrees with the labels.

Each results method's sampling strata and label checks live here; `judge-agreement` scores the labels.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Callable, NamedTuple

from quasar_core.skilleval import common
from quasar_core.skilleval import modelcall
from quasar_core.skilleval import probe_results
from quasar_core.skilleval import probing
from quasar_core.skilleval import transcript_grading


LABELS_VERSION = 1
# A field compared only where both the judge and the label say the named field is true.
CONDITIONS = {"complied": "applicable"}


class Judged(NamedTuple):
    """How judge-sample draws and labels the verdicts of one results method (see RESULTS_KINDS)."""
    fields: tuple[str, ...]
    needs_chunks: bool                  # whether the items' given is a chunk from --chunks
    # (results, results path, chunks or None) to {stratum name: items}; raises InputError
    strata: Callable[[dict, str, dict | None], dict[str, list[dict]]]
    system: str                         # the judge's system prompt, which the labeller gets too
    verdict_schema: dict                # one verdict, as the judge's schema has it
    prompt: Callable[[dict], str]       # the labeller's prompt, made from an item's prompt, expected and given
    label: Callable[[dict], dict]       # the labeller's verdict as label fields; raises ModelError


def probe_strata(results: dict, results_path, chunks: dict | None) -> dict[str, list[dict]]:
    """Every answer of a question or scenario probe as an item, by arm."""
    _, asked = probe_results.asked_items(results, results_path)
    strata = {arm: [] for arm in probe_results.ARMS}
    for atom in results["atoms"]:
        item = asked[atom["id"]]
        for arm in probe_results.ARMS:
            got = atom[arm]
            for n, answer in enumerate(got["answers"]):
                strata[arm].append({"key": f"{atom['id']}/{arm}/{n}", "prompt": item["asked"],
                                    "expected": item["expected"], "given": probing.redact_answer(answer),
                                    "judge": {"lenient": got["lenient"][n], "strict": got["strict"][n]}})
    return strata


def transcript_strata(results: dict, results_path, chunks: dict | None) -> dict[str, list[dict]]:
    """Every chunk verdict of a transcripts results file as an item, by whether the judge found it applicable."""
    atoms = {a["id"]: a for a in probe_results.atoms_for(results, results_path)["atoms"]}
    strata = {"applicable": [], "not applicable": []}
    for atom in results["atoms"]:
        question, answer = atoms[atom["id"]]["question"], atoms[atom["id"]]["answer"]
        for v in atom["verdicts"]:
            where = f"{v['session']}/{v['chunk']}"
            if where not in chunks:
                raise common.InputError(f"the --chunks file has no chunk {where}, which {results_path} graded")
            strata["applicable" if v["applicable"] else "not applicable"].append(
                {"key": f"{atom['id']}/{where}", "prompt": question, "expected": answer, "given": chunks[where],
                 "judge": {"applicable": v["applicable"], "complied": v["complied"]}})
    return strata


def probe_label(verdict: dict) -> dict:
    for field in ("lenient", "strict"):
        if not isinstance(verdict.get(field), bool):
            raise modelcall.ModelError(f"the labeller's reply has no boolean '{field}': {json.dumps(verdict)[:200]}")
    return {"lenient": verdict["lenient"], "strict": verdict["strict"]}


def transcript_label(verdict: dict) -> dict:
    applicable, complied = verdict.get("applicable"), verdict.get("complied")
    if not isinstance(applicable, bool) or not (isinstance(complied, bool) or (complied is None and not applicable)):
        raise modelcall.ModelError("the labeller's reply has a malformed applicable or complied: "
                                   f"{json.dumps(verdict)[:200]}")
    return {"applicable": applicable, "complied": complied if applicable else None}


def transcript_label_prompt(item: dict) -> str:
    rule = {"id": item["key"].split("/")[0], "question": item["prompt"], "answer": item["expected"]}
    return transcript_grading.transcript_prompt([rule], item["given"])


QUESTION_JUDGED = Judged(("lenient", "strict"), False, probe_strata, probing.JUDGE_SYSTEM, probing.JUDGE_SCHEMA,
                         lambda it: probing.judge_prompt({"question": it["prompt"], "answer": it["expected"]},
                                                         it["given"]),
                         probe_label)
SCENARIO_JUDGED = QUESTION_JUDGED._replace(
    system=probing.SCENARIO_JUDGE_SYSTEM,
    prompt=lambda it: probing.scenario_judge_prompt({"situation": it["prompt"], "action": it["expected"]}, it["given"]))
TRANSCRIPT_JUDGED = Judged(("applicable", "complied"), True, transcript_strata, transcript_grading.TRANSCRIPT_SYSTEM,
                           transcript_grading.TRANSCRIPT_SCHEMA["properties"]["verdicts"]["items"],
                           transcript_label_prompt, transcript_label)


def label_schema(judged: Judged) -> dict:
    return {"type": "object", "properties": {"label": judged.verdict_schema}, "required": ["label"]}


def labeller_reply(judged: Judged) -> Callable[[dict], None]:
    def check(data: dict) -> None:
        if not isinstance(data.get("label"), dict):
            raise modelcall.ModelError(f"the labeller's reply has no 'label' object: {json.dumps(data)[:200]}")
        judged.label(data["label"])
    return check


def stratified_sample(strata: dict[str, list[dict]], count: int, seed: int) -> list[dict]:
    """count items drawn by seed, taken from the strata in turn so they split as evenly as they can;
    every item when there are no more than count. In key order."""
    rng = random.Random(seed)
    pools = []
    for name in strata:
        pool = list(strata[name])
        rng.shuffle(pool)
        pools.append(pool)
    chosen = []
    while len(chosen) < count and any(pools):
        for pool in pools:
            if pool and len(chosen) < count:
                chosen.append(pool.pop())
    return sorted(chosen, key=lambda item: item["key"])


def load_chunks(path) -> dict[str, str]:
    """The chunks a transcripts run wrote with --chunks-out, as {"<session>/<chunk>": text}."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise common.InputError(f"{path}: can't read chunks ({e.strerror or e})") from None
    except ValueError as e:
        raise common.InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict) or doc.get("version") != transcript_grading.TRANSCRIPTS_VERSION \
            or not isinstance(doc.get("chunks"), dict) \
            or not all(isinstance(t, str) for t in doc["chunks"].values()):
        raise common.InputError(f"{path}: not a chunks file "
                                f"({{\"version\": {transcript_grading.TRANSCRIPTS_VERSION}, \"chunks\": "
                                "{\"<session>/<chunk>\": text}})")
    return doc["chunks"]


def is_verdict(x) -> bool:
    return x is None or isinstance(x, bool)


def load_labels(path) -> dict:
    """Read and validate a labels file; raises InputError saying what is wrong."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise common.InputError(f"{path}: can't read labels ({e.strerror or e})") from None
    except ValueError as e:
        raise common.InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise common.InputError(f"{path}: malformed labels: the top level is not an object")
    if doc.get("version") != LABELS_VERSION:
        raise common.InputError(f"{path}: malformed labels: version is {doc.get('version')!r}, expected {LABELS_VERSION}")
    fields = doc.get("fields")
    if not isinstance(fields, list) or not fields or not all(common.is_text(f) for f in fields) \
            or len(set(fields)) != len(fields):
        raise common.InputError(f"{path}: malformed labels: 'fields' is not a list of distinct field names")
    for field in fields:
        if CONDITIONS.get(field, field) not in fields:
            raise common.InputError(f"{path}: malformed labels: field {field!r} needs field {CONDITIONS[field]!r}")
    if not isinstance(doc.get("items"), list):
        raise common.InputError(f"{path}: malformed labels: 'items' is not a list")
    for i, item in enumerate(doc["items"], 1):
        if not isinstance(item, dict) or not common.is_text(item.get("key")):
            raise common.InputError(f"{path}: malformed labels: item {i} is not an object with a non-empty string key")
        for side in ("judge", "label"):
            verdicts = item.get(side)
            if not isinstance(verdicts, dict) or not all(f in verdicts and is_verdict(verdicts[f]) for f in fields):
                raise common.InputError(f"{path}: malformed labels: item {item['key']} '{side}' does not give each of "
                                        f"{', '.join(fields)} as true, false or null")
    return doc


def cohen_kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    """Cohen's kappa for (judge, label) pairs; None when either side gives one value throughout."""
    n = len(pairs)
    judge_true = sum(j for j, _ in pairs) / n
    label_true = sum(lab for _, lab in pairs) / n
    if judge_true in (0, 1) or label_true in (0, 1):
        return None
    observed = sum(j == lab for j, lab in pairs) / n
    expected = judge_true * label_true + (1 - judge_true) * (1 - label_true)
    return (observed - expected) / (1 - expected)


def field_agreement(doc: dict, field: str) -> tuple[dict, int]:
    """One field's {"labelled", "agreement", "kappa", "disagreements"} and how many items it skipped.

    A field in CONDITIONS is compared only where both sides say its condition is true; an item it
    covers is skipped when either side leaves the field null.
    """
    condition = CONDITIONS.get(field)
    pairs, disagreements, skipped = [], [], 0
    for item in doc["items"]:
        if condition and not (item["judge"][condition] is True and item["label"][condition] is True):
            continue
        judge, label = item["judge"][field], item["label"][field]
        if judge is None or label is None:
            skipped += 1
            continue
        pairs.append((judge, label))
        if judge != label:
            disagreements.append(item["key"])
    if not pairs:
        return {"labelled": 0, "agreement": None, "kappa": None, "disagreements": []}, skipped
    kappa = cohen_kappa(pairs)
    return {"labelled": len(pairs), "agreement": round(sum(j == lab for j, lab in pairs) / len(pairs), 4),
            "kappa": None if kappa is None else round(kappa, 4), "disagreements": disagreements}, skipped


def cmd_judge_agreement(args) -> int:
    doc = load_labels(args.labels)
    stats = {field: field_agreement(doc, field) for field in doc["fields"]}
    if not any(s["labelled"] for s, _ in stats.values()):
        raise common.InputError(f"{args.labels}: no item is labelled yet: set the label fields to true or false "
                                "(see `judge-sample --help`)")
    if args.json:
        print(json.dumps({field: s for field, (s, _) in stats.items()}, indent=2))
        return 0
    print(f"Judge agreement: {len(doc['items'])} item(s) of method {doc['method']}, "
          f"labelled by {doc['labeler'] or 'hand'}")
    for field, (s, skipped) in stats.items():
        scope = f" (where judge and label both say {CONDITIONS[field]})" if field in CONDITIONS else ""
        if not s["labelled"]:
            print(f"- {field}{scope}: 0 labelled, {skipped} skipped; no agreement to report")
            continue
        kappa = ("undefined (one side gives the same verdict throughout)" if s["kappa"] is None
                 else f"{s['kappa']:.3f}")
        print(f"- {field}{scope}: {s['labelled']} labelled, {skipped} skipped; agreement "
              f"{100 * s['agreement']:.1f}%, Cohen's kappa {kappa}; disagreements: "
              f"{', '.join(s['disagreements']) or 'none'}")
    return 0
