#!/bin/sh
# Shows the stats command: exact p-values, Benjamini-Hochberg q-values and
# borderline atoms. Run from the repository root:
#   sh tests/fixtures/skilleval/stats-demo.sh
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

# The fake model gives every sample of an arm the same verdict, so each arm is
# unanimous: every taught atom sits at the p floor, and none is borderline.
echo "== atomize --count 6, probe --samples 5 --placebo evals/placebo.md, then stats"
skilleval atomize "$skill" --out "$tmp" --count 6 > /dev/null
skilleval probe "$skill" --atoms "$tmp/atoms.json" --out "$tmp/results.json" --samples 5 \
    --placebo evals/placebo.md > /dev/null
skilleval stats "$tmp/results.json"

# The committed fixture has mixed verdicts over 3 samples: the harmful atom's p
# is above the floor, and several atoms are one verdict away from another outcome.
echo
echo "== stats tests/fixtures/skilleval/results-base.json (3 samples, mixed verdicts)"
skilleval stats tests/fixtures/skilleval/results-base.json
