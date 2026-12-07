#!/bin/sh
# Shows compare's moved-atom report. Run from the repository root:
#   sh tests/fixtures/skilleval/moved-demo.sh
# Every model call goes to tests/fake_claude.py, and everything is written to a
# temporary directory.
set -eu

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export QUASAR_SKILLEVAL_CLAUDE=tests/fake_claude.py
export QUASAR_SKILLEVAL_CACHE="$tmp/cache"
skill=tests/fixtures/skilleval/sample-skill.md
committed=docs/experiments/skilleval-behavior/probe/coder-question.json

skilleval() {
    python3 scripts/skilleval.py "$@" < /dev/null
}

# The fake model answers by line number, so the demo moves the file's last atom:
# every other atom keeps its line and both probes agree.
echo "== The workflow: atomize, probe, move one rule to the end (mutate --kind bury), probe again"
skilleval atomize "$skill" --out "$tmp" --count 6
skilleval probe "$skill" --atoms "$tmp/atoms.json" --out "$tmp/base.json"
skilleval mutate "$skill" --atoms "$tmp/atoms.json" --atom a05 --kind bury --out "$tmp/buried.md"
skilleval probe "$tmp/buried.md" --atoms "$tmp/atoms.json" --out "$tmp/new.json"

echo
echo "== compare BASE NEW --skill EDITED: the probes agree, and the move is reported"
skilleval compare "$tmp/base.json" "$tmp/new.json" --skill "$tmp/buried.md"
echo "exit status: $?"

echo
echo "== The same with --no-moved"
status=0
skilleval compare "$tmp/base.json" "$tmp/new.json" --skill "$tmp/buried.md" --no-moved || status=$?
echo "exit status: $status"

echo
echo "== A result committed before atomize recorded the file's text, compared with itself"
skilleval compare "$committed" "$committed" --skill agents/coder.md
echo "exit status: $?"
