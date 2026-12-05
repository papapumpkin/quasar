#!/bin/sh
# Reruns the skilleval-behavior experiment (docs/experiments/2026-12-04-skilleval-behavior.md).
# Run from the repository root, one stage at a time, in this order (the cap's priority order):
#
#   sh docs/experiments/skilleval-behavior/rerun.sh fillers
#   sh docs/experiments/skilleval-behavior/rerun.sh subjects      # atoms and scenarios
#   sh docs/experiments/skilleval-behavior/rerun.sh task-mutants  # mutants for the task evals
#   sh docs/experiments/skilleval-behavior/rerun.sh probes        # priority 1
#   sh docs/experiments/skilleval-behavior/rerun.sh mutation      # priority 1
#   sh docs/experiments/skilleval-behavior/rerun.sh judge         # priority 2
#   sh docs/experiments/skilleval-behavior/rerun.sh transcripts REPO OUT   # priority 3
#   sh docs/experiments/skilleval-behavior/rerun.sh context       # priority 4
#   sh docs/experiments/skilleval-behavior/rerun.sh tasks         # priority 5
#
# REPO is the checkout whose agent sessions to read; OUT is a directory outside the
# repository for transcript results, chunks and labels, which hold session content and
# must never be committed. Every model call is cached, so an unchanged rerun is free.
set -eu

E=docs/experiments/skilleval-behavior
SE="python3 scripts/skilleval.py"
SUBJECTS="run coder frontend-design discernment-nudge"
JOBS="${JOBS:-8}"   # model calls in parallel; changes speed only, not results or cache keys

skill_of() {
    case "$1" in
        run) echo skills/run/SKILL.md ;;
        coder) echo agents/coder.md ;;
        frontend-design|discernment-nudge) echo "evals/external/anthropics-skills/$1/SKILL.md" ;;
        *) echo "unknown subject $1" >&2; exit 2 ;;
    esac
}

stage_fillers() {
    # One filler per subject: the other three subjects' files, concatenated in subject order.
    for s in $SUBJECTS; do
        out="$E/filler-$s.md"
        : > "$out"
        for o in $SUBJECTS; do
            [ "$o" = "$s" ] && continue
            [ -s "$out" ] && printf '\n' >> "$out"
            cat "$(skill_of "$o")" >> "$out"
        done
    done
}

stage_subjects() {
    for s in $SUBJECTS; do
        $SE atomize "$(skill_of "$s")" --out "$E/subjects/$s"
        $SE scenarios "$(skill_of "$s")" --atoms "$E/subjects/$s/atoms.json" --out "$E/subjects/$s"
    done
}

stage_task_mutants() {
    # One delete mutant per atom a task exercises; its tasks file holds only those tasks.
    for s in coder frontend-design; do
        for atom in $(python3 -c 'import json,sys; print(" ".join(sorted({a for t in json.load(open(sys.argv[1]))["tasks"] for a in t.get("atoms", [])})))' "$E/tasks/$s/tasks.json"); do
            $SE mutate "$(skill_of "$s")" --atoms "$E/subjects/$s/atoms.json" --atom "$atom" --kind delete \
                --out "$E/tasks/$s/mutant-$atom.md"
            python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); d["tasks"]=[t for t in d["tasks"] if sys.argv[2] in t.get("atoms", [])]; open(sys.argv[3],"w").write(json.dumps(d, indent=2)+"\n")' \
                "$E/tasks/$s/tasks.json" "$atom" "$E/tasks/$s/tasks-$atom.json"
        done
    done
}

stage_probes() {
    for s in $SUBJECTS; do
        $SE probe --jobs "$JOBS" "$(skill_of "$s")" --atoms "$E/subjects/$s/atoms.json" --samples 3 \
            --out "$E/probe/$s-question.json"
        $SE probe --jobs "$JOBS" "$(skill_of "$s")" --atoms "$E/subjects/$s/atoms.json" --samples 3 \
            --scenarios "$E/subjects/$s/scenarios.json" --out "$E/probe/$s-scenario.json"
    done
}

stage_mutation() {
    for s in $SUBJECTS; do
        $SE mutation-test --jobs "$JOBS" "$(skill_of "$s")" --atoms "$E/subjects/$s/atoms.json" \
            --kinds delete,bury,contradict --count 6 --samples 3 --seed 1 --filler "$E/filler-$s.md" \
            --out "$E/mutation/$s-question.json"
        $SE mutation-test --jobs "$JOBS" "$(skill_of "$s")" --atoms "$E/subjects/$s/atoms.json" \
            --kinds delete,bury,contradict --count 6 --samples 3 --seed 1 --filler "$E/filler-$s.md" \
            --scenarios "$E/subjects/$s/scenarios.json" --out "$E/mutation/$s-scenario.json"
    done
}

stage_judge() {
    for m in question scenario; do
        $SE judge-sample --jobs "$JOBS" "$E/probe/run-$m.json" --count 30 --seed 1 --labeler opus \
            --out "$E/labels/run-$m.labels.json"
        $SE judge-agreement --json "$E/labels/run-$m.labels.json" > "$E/labels/run-$m.agreement.json"
    done
}

stage_transcripts() {
    repo="$1" out="$2"
    mkdir -p "$out"
    for s in run coder; do
        $SE transcripts --jobs "$JOBS" "$(skill_of "$s")" --atoms "$E/subjects/$s/atoms.json" --repo "$repo" \
            --max-sessions 20 --chunks-out "$out/$s.chunks.json" --out "$out/$s.transcripts.json"
        $SE judge-sample --jobs "$JOBS" "$out/$s.transcripts.json" --chunks "$out/$s.chunks.json" --count 30 --seed 1 \
            --labeler opus --out "$out/$s.labels.json"
        $SE judge-agreement --json "$out/$s.labels.json" > "$out/$s.agreement.json"
    done
    # The committed summary: per-atom counts, session count, cost and agreement; no evidence, no chunks.
    python3 - "$out" "$E/transcripts-summary.json" <<'PY'
import json, sys
out, dest = sys.argv[1], sys.argv[2]
summary = {"version": 1, "subjects": {}}
for s in ("run", "coder"):
    res = json.load(open(f"{out}/{s}.transcripts.json"))
    summary["subjects"][s] = {
        "skill": res["skill"], "skill_sha256": res["skill_sha256"], "atoms_sha256": res["atoms_sha256"],
        "judge": res["judge"], "sessions": res["sessions"], "cost_usd": res["cost_usd"],
        "atoms": [{k: a[k] for k in ("id", "applicable", "complied", "violated")} for a in res["atoms"]],
        "agreement": json.load(open(f"{out}/{s}.agreement.json")),
    }
open(dest, "w").write(json.dumps(summary, indent=2) + "\n")
PY
}

stage_context() {
    for s in $SUBJECTS; do
        $SE mutation-test --jobs "$JOBS" "$(skill_of "$s")" --atoms "$E/subjects/$s/atoms.json" \
            --kinds bury --count 6 --samples 3 --seed 1 --filler "$E/filler-$s.md" \
            --scenarios "$E/subjects/$s/scenarios.json" --context "$E/filler-$s.md" \
            --out "$E/mutation/$s-scenario-context.json"
    done
}

stage_tasks() {
    # No QUASAR_SKILLEVAL_* variable may be exported here: the agent inherits the environment.
    for v in $(env | sed -n 's/^\(QUASAR_SKILLEVAL_[A-Z_]*\)=.*/\1/p'); do unset "$v"; done
    cache="$HOME/.cache/agent-runs"
    $SE tasks "$E/tasks/frontend-design/tasks.json" --skill "$(skill_of frontend-design)" \
        --arms without,installed,inline --trials 3 --cache "$cache" --out "$E/task-results/frontend-design.json"
    $SE tasks "$E/tasks/coder/tasks.json" --skill "$(skill_of coder)" \
        --arms without,inline --trials 3 --cache "$cache" --out "$E/task-results/coder.json"
    for s in coder frontend-design; do
        for f in "$E/tasks/$s"/tasks-*.json; do
            atom=$(basename "$f" .json); atom=${atom#tasks-}
            $SE tasks "$f" --skill "$(skill_of "$s")" --arms "inline:$E/tasks/$s/mutant-$atom.md" \
                --trials 3 --cache "$cache" --out "$E/task-results/$s-mutant-$atom.json"
        done
    done
}

stage="${1:-}"
case "$stage" in
    fillers) stage_fillers ;;
    subjects) stage_subjects ;;
    task-mutants) stage_task_mutants ;;
    probes) stage_probes ;;
    mutation) stage_mutation ;;
    judge) stage_judge ;;
    transcripts) [ $# -eq 3 ] || { echo "usage: rerun.sh transcripts REPO OUT" >&2; exit 2; }; stage_transcripts "$2" "$3" ;;
    context) stage_context ;;
    tasks) stage_tasks ;;
    *) echo "usage: rerun.sh fillers|subjects|task-mutants|probes|mutation|judge|transcripts REPO OUT|context|tasks" >&2; exit 2 ;;
esac
