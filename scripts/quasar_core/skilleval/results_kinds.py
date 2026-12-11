"""Results kinds: the registry that tells results documents apart by method, and the commands that read them.

Those commands are `stats`, `report`, `compare`, `resample` and `judge-sample`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, NamedTuple

from quasar_core.skilleval import common
from quasar_core.skilleval import comparing
from quasar_core.skilleval import judge_check
from quasar_core.skilleval import modelcall
from quasar_core.skilleval import paired_tasks
from quasar_core.skilleval import probe_results
from quasar_core.skilleval import probing
from quasar_core.skilleval import pvalues
from quasar_core.skilleval import reporting
from quasar_core.skilleval import resampling
from quasar_core.skilleval import transcript_grading


def load_results(path) -> dict:
    """Read a results file and validate it by its method's kind (see RESULTS_KINDS).

    A document with no method is a question probe's. The kind's defaults fill the optional
    fields it leaves out. Raises InputError saying what is wrong.
    """
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except OSError as e:
        raise common.InputError(f"{path}: can't read results ({e.strerror or e})") from None
    except ValueError as e:
        raise common.InputError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(doc, dict):
        raise common.InputError(f"{path}: malformed results: the top level is not an object")
    method = doc.get("method", "question")
    if not isinstance(method, str) or method not in RESULTS_KINDS:
        raise common.InputError(f"{path}: unknown results method {method!r} (known: {', '.join(RESULTS_KINDS)})")
    kind = RESULTS_KINDS[method]
    problem = kind.validate(doc)
    if problem:
        raise common.InputError(f"{path}: malformed results: {problem}")
    return {**kind.defaults, **doc, "method": method}


def cmd_stats(args) -> int:
    results = load_results(args.results)
    if results["method"] not in probe_results.METHODS:
        raise common.InputError(f"stats needs the results of a question or scenario probe; {args.results} holds "
                                f"{results['method']!r} results")
    sig = pvalues.significance(results, args.alpha)
    sys.stdout.write(json.dumps(pvalues.stats_json(sig), indent=2) + "\n" if args.json else pvalues.stats_markdown(sig))
    return 0


def cmd_report(args) -> int:
    results = load_results(args.results)
    return RESULTS_KINDS[results["method"]].report(results, args)


def cmd_compare(args) -> int:
    base = load_results(args.base)
    new = load_results(args.new)
    comparing.check_comparable(base, new, args.base, args.new)
    compare = RESULTS_KINDS[new["method"]].compare
    if compare is None:
        raise common.InputError(f"compare does not support results of method {new['method']!r}")
    return compare(base, new, args)


# Model names that managed settings can remap: results recording one may not have been measured by it.
ALIASES = ("haiku", "sonnet", "opus")


def resample_inputs(args) -> tuple[dict, dict, dict, str, str | None]:
    """resample's inputs, checked in the order `resample --help` gives: (BASE, NEW, the atoms
    document, the text BASE was probed on, the context text or None). Raises InputError."""
    base, new = load_results(args.base), load_results(args.new)
    for path, results in ((args.base, base), (args.new, new)):
        if results["method"] not in probe_results.METHODS:
            raise common.InputError(f"resample needs the results of question or scenario probes; {path} holds "
                                    f"{results['method']!r} results")
    comparing.check_comparable(base, new, args.base, args.new)
    atoms_doc, _ = comparing.compared_items(base, new, args.base, args.new)
    for field in ("answerer", "judge"):
        if base[field] != new[field]:
            raise common.InputError(f"{args.base} and {args.new} were probed with different {field} models "
                                    f"({base[field]!r} vs {new[field]!r}), so one model's samples can't stand for both")
    for field in ("answerer", "judge"):
        if new[field] in ALIASES:
            raise common.InputError(f"{args.base} and {args.new} record the {field} as the bare alias {new[field]!r}, "
                                    "which managed settings may have remapped to another model, so fresh samples "
                                    "would not be comparable with them: probe both files again with pinned model ids")
    if base["skill_sha256"] == new["skill_sha256"]:
        raise common.InputError(f"{args.base} and {args.new} were probed on the same file (their skill_sha256 are "
                                "equal), so their samples share cache keys and there is nothing to tell apart")
    comparing.check_skill_file("--skill", args.skill, new, args.new)
    if args.base_skill is not None:
        comparing.check_skill_file("--base-skill", args.base_skill, base, args.base)
        base_text = Path(args.base_skill).read_text()
    elif "skill_text" in atoms_doc and atoms_doc["skill_sha256"] == base["skill_sha256"]:
        base_text = atoms_doc["skill_text"]
    else:
        raise common.InputError(f"the atoms file {base['atoms_file']} does not record the text of the file "
                                f"{args.base} was probed on: give that file with --base-skill")
    if new["context_sha256"] is None:
        if args.context is not None:
            raise common.InputError(f"--context {args.context} was given, but {args.base} and {args.new} were "
                                    "probed without a context file")
        return base, new, atoms_doc, base_text, None
    if args.context is None:
        raise common.InputError(f"{args.base} and {args.new} were probed with a context file: give it with --context")
    if not Path(args.context).is_file():
        raise common.InputError(f"--context {args.context}: no such file")
    if common.sha256_file(args.context) != new["context_sha256"]:
        raise common.InputError(f"--context {args.context} has changed since {args.new} was probed "
                                "(its hash differs from context_sha256)")
    return base, new, atoms_doc, base_text, Path(args.context).read_text().rstrip()


def cmd_resample(args) -> int:
    base, new, atoms_doc, base_text, context = resample_inputs(args)
    regressed = {a["id"] for a in comparing.regressions_of(base, new)}
    scenarios = probe_results.scenarios_for(new, args.new) if new["method"] == "scenario" else None
    _, base_system, judge_system, items = probing.probe_items(atoms_doc["atoms"], scenarios)
    items = [item for item in items if item[0]["id"] in regressed]
    systems = {"base": probing.arm_system("with", base_text, base=base_system, context=context),
               "new": probing.arm_system("with", Path(args.skill).read_text(), base=base_system, context=context)}
    first = max(base["samples"], new["samples"])
    indices = range(first, first + args.samples)
    by_key, cost = probing.ask_and_judge([(item, side, n) for item in items for side in resampling.RESAMPLED
                                          for n in indices],
                                         systems, answerer=new["answerer"], judge=new["judge"],
                                         judge_system=judge_system, cache_dir=Path(args.cache), jobs=args.jobs)
    doc = {"version": resampling.RESAMPLE_VERSION, "method": "resample",
           "base": common.stored_path(args.base), "base_sha256": common.sha256_file(args.base),
           "new": common.stored_path(args.new), "new_sha256": common.sha256_file(args.new),
           "base_skill_sha256": base["skill_sha256"], "new_skill_sha256": new["skill_sha256"],
           "answerer": new["answerer"], "judge": new["judge"], "samples": args.samples, "first_sample": first,
           "alpha": args.alpha, "cost_usd": round(cost, 6),
           "atoms": [{"id": atom["id"], **{side: probing.arm_record(by_key, atom["id"], side, indices)
                                           for side in resampling.RESAMPLED}}
                     for atom, *_ in items]}
    common.write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    verdicts = resampling.resample_verdicts(doc)
    for atom in doc["atoms"]:
        print(resampling.resample_line(atom, verdicts[atom["id"]]))
    print(f"resample: {len(doc['atoms'])} atom(s), {args.samples} samples per file from sample {first}, "
          f"cost ${doc['cost_usd']:.4f}")
    return 0


def judge_sample(results_path: Path, *, chunks_path: Path | None, count: int, seed: int, labeler: str | None,
                 cache_dir: Path | None, jobs: int) -> tuple[dict, dict[str, int], float]:
    """The labels document, how many sampled items came from each stratum, and the labeller's cost."""
    results = load_results(results_path)
    judged = RESULTS_KINDS[results["method"]].judged
    if judged is None:
        raise common.InputError(f"{results_path}: judge-sample takes question, scenario or transcripts results, "
                                f"not method {results['method']!r}")
    if judged.needs_chunks and chunks_path is None:
        raise common.InputError(f"{results['method']} results need --chunks CHUNKS_JSON, the file `transcripts "
                                "--chunks-out` wrote, so the labeller can read what the judge read")
    if not judged.needs_chunks and chunks_path is not None:
        raise common.InputError("--chunks applies to transcripts results only")
    strata = judged.strata(results, results_path, None if chunks_path is None else judge_check.load_chunks(chunks_path))
    items = judge_check.stratified_sample(strata, count, seed)
    keys = {name: {item["key"] for item in pool} for name, pool in strata.items()}
    drawn = {name: sum(item["key"] in keys[name] for item in items) for name in strata}
    labels = [{field: None for field in judged.fields} for _ in items]
    cost = 0.0
    if labeler is not None:
        def ask(item):
            try:
                return modelcall.call_model(labeler, judged.system, judged.prompt(item), judge_check.label_schema(judged),
                                            cache_dir=cache_dir, validate=judge_check.labeller_reply(judged))
            except modelcall.ModelError as e:
                raise modelcall.ModelError(f"item {item['key']}: {e}", e.cost_usd) from None
        # Items whose prompts are identical get one call between them. Asked in parallel, they
        # would race the cache: sometimes both paid, sometimes one got the other's stored reply.
        first = {}
        for item in items:
            first.setdefault(judged.prompt(item), item)
        asked = dict(zip(first, common.parallel(ask, list(first.values()), jobs)))
        labels = [judged.label(asked[judged.prompt(item)]["data"]["label"]) for item in items]
        cost = sum(r["cost_usd"] for r in asked.values())
    doc = {
        "version": judge_check.LABELS_VERSION,
        "results_file": common.stored_path(results_path),
        "results_sha256": common.sha256_file(results_path),
        "chunks_file": None if chunks_path is None else common.stored_path(chunks_path),
        "method": results["method"],
        "labeler": labeler,
        "fields": list(judged.fields),
        "items": [{**item, "label": label} for item, label in zip(items, labels)],
    }
    return doc, drawn, cost


def cmd_judge_sample(args) -> int:
    doc, drawn, cost = judge_sample(Path(args.results), chunks_path=None if args.chunks is None else Path(args.chunks),
                                    count=args.count, seed=args.seed, labeler=args.labeler,
                                    cache_dir=Path(args.cache), jobs=args.jobs)
    common.write_atomic(Path(args.out), json.dumps(doc, indent=2) + "\n")
    split = ", ".join(f"{n} {name}" for name, n in drawn.items())
    who = (f"labelled by {doc['labeler']}, cost ${cost:.4f}" if doc["labeler"]
           else "labels empty: fill them in, then run judge-agreement")
    print(f"judge-sample: {len(doc['items'])} item(s) of method {doc['method']} ({split}); {who}")
    return 0


class ResultsKind(NamedTuple):
    """How report and compare handle the results of one method (see RESULTS_KINDS)."""
    validate: Callable[[dict], str | None]          # the document's problem, or None
    report: Callable[[dict, argparse.Namespace], int]
    compare: Callable[[dict, dict, argparse.Namespace], int] | None   # None: compare exits 2
    defaults: dict = {}                             # optional fields' values when absent
    judged: judge_check.Judged | None = None                    # None: judge-sample exits 2


PROBE_DEFAULTS = {"context_sha256": None, "scenarios_file": None, "scenarios_sha256": None}

# The one place results documents are told apart: method name to kind. A document with no
# method is a question probe's.
RESULTS_KINDS: dict[str, ResultsKind] = {
    "question": ResultsKind(probe_results.results_problem, reporting.report_probe, comparing.compare_probe,
                            PROBE_DEFAULTS, judge_check.QUESTION_JUDGED),
    "scenario": ResultsKind(probe_results.results_problem, reporting.report_probe, comparing.compare_probe,
                            PROBE_DEFAULTS, judge_check.SCENARIO_JUDGED),
    "transcripts": ResultsKind(transcript_grading.transcripts_problem, transcript_grading.report_transcripts, None,
                               judged=judge_check.TRANSCRIPT_JUDGED),
    "tasks": ResultsKind(paired_tasks.tasks_problem, paired_tasks.report_tasks, None, judged=None),
}
