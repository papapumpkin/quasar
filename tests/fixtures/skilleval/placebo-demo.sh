#!/bin/sh
# Shows probe's placebo arm and the nonspecific outcome. Run from the repository root:
#   sh tests/fixtures/skilleval/placebo-demo.sh
# Every model call goes to tests/fake_claude.py, and everything is written to a
# temporary directory.
set -eu

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export QUASAR_SKILLEVAL_CLAUDE=tests/fake_claude.py
export QUASAR_SKILLEVAL_CACHE="$tmp/cache"
skill=tests/fixtures/skilleval/sample-skill.md

skilleval() {
    python3 scripts/skilleval.py "$@" < /dev/null
}

# One probe's outcome counts table, the atoms listed under "## Nonspecific atoms"
# and every atom's strict outcome.
show() {
    skilleval report "$1" > "$tmp/report.md"
    sed -n '/^## Outcome counts$/,/^## Harmful atoms$/p' "$tmp/report.md" | sed -n '3,9p'
    ids=$(sed -n '/^## Nonspecific atoms$/,/^## Per-line view$/s/^### \([^ ]*\) .*/\1/p' "$tmp/report.md" \
        | paste -sd ' ' -)
    echo "Listed under ## Nonspecific atoms: ${ids:-none}"
    python3 -c "import json, sys; print('Strict outcomes: ' + ', '.join(a['id'] + ' ' + a['outcome']['strict'] for a in json.load(open(sys.argv[1]))['atoms']))" "$1"
}

# The fake answerer echoes line N of the <skill> block for a question naming
# "rule number N", as the fake atomizer's questions do: the placebo's line N
# states another rule, so the placebo arm fails where the skill passes.
echo "== atomize --count 6, then probe --placebo evals/placebo.md (questions name a rule number)"
skilleval atomize "$skill" --out "$tmp" --count 6 > /dev/null
skilleval probe "$skill" --atoms "$tmp/atoms.json" --out "$tmp/numbered.json" --samples 2 --placebo evals/placebo.md
show "$tmp/numbered.json"

# The committed atoms' questions name no rule number, so the fake gives the
# placebo arm the with-arm's answer: what the skill passes, the placebo passes too.
echo
echo "== probe --placebo evals/placebo.md with tests/fixtures/skilleval/atoms-sample.json (no rule numbers)"
skilleval probe "$skill" --atoms tests/fixtures/skilleval/atoms-sample.json --out "$tmp/sample.json" \
    --samples 2 --placebo evals/placebo.md
show "$tmp/sample.json"

echo
echo "== compare a placebo result with a result without a placebo arm"
skilleval probe "$skill" --atoms tests/fixtures/skilleval/atoms-sample.json --out "$tmp/plain.json" --samples 2
root=$(pwd)
status=0
(cd "$tmp" && python3 "$root/scripts/skilleval.py" compare plain.json sample.json < /dev/null 2>&1) || status=$?
echo "exit status: $status"
