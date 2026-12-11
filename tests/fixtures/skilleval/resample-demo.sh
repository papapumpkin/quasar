#!/bin/sh
# Shows resample and compare --resample telling a sampling flip from a real loss.
# Run from the repository root:
#   sh tests/fixtures/skilleval/resample-demo.sh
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

# compare's report is long: print only its regression headings, the
# re-sampled atom lines, the waiver bullets and the result lines.
compare() {
    status=0
    skilleval compare "$tmp/base.json" "$tmp/new.json" --skill "$tmp/edited.md" "$@" > "$tmp/compare.txt" \
        || status=$?
    grep -E '^(### |- a[0-9]|PASS:|FAIL:|Re-sampled as)' "$tmp/compare.txt" || true
    echo "exit status: $status"
}

echo "== atomize --count 6, probe the file and a copy whose a03 rule changed (4 -> 5 minutes), --samples 3"
sed 's/4 minutes for black/5 minutes for black/' "$skill" > "$tmp/edited.md"
skilleval atomize "$skill" --out "$tmp" --count 6 > /dev/null
skilleval probe "$skill" --atoms "$tmp/atoms.json" --out "$tmp/base.json" --samples 3
skilleval probe "$tmp/edited.md" --atoms "$tmp/atoms.json" --out "$tmp/new.json" --samples 3

# The fake model gives every sample of an arm the same verdict, so a flip can
# only be simulated: a02 is untouched by the edit and its with-arm passed in BASE.
# Its without-arm passes too, so the flip also lists it as harmful in NEW.
echo
echo "== Simulated sampling flip: a02 (untouched, passed in BASE) set to strict T F F with the skill in NEW"
python3 - "$tmp/new.json" <<'EOF'
import json, sys
sys.path.insert(0, "scripts")
from quasar_core.skilleval import probe_results
path = sys.argv[1]
results = json.load(open(path))
atom = next(a for a in results["atoms"] if a["id"] == "a02")
atom["with"]["strict"] = [True, False, False]
atom["outcome"] = probe_results.atom_outcomes(atom)
json.dump(results, open(path, "w"), indent=2)
EOF

echo
echo "== compare BASE NEW: two regressions"
compare

echo
echo "== resample BASE NEW: 9 fresh with-skill samples of each file per regressed atom"
skilleval resample "$tmp/base.json" "$tmp/new.json" --skill "$tmp/edited.md" --out "$tmp/resample.json"
echo "exit status: $?"

echo
echo "== compare BASE NEW --resample: the flip is cleared, the loss still fails"
compare --resample "$tmp/resample.json"

echo
echo "== The same with a waiver for a03 whose reason makes no claim"
echo '{"a03": "The steeping time changed on purpose."}' > "$tmp/waivers.json"
compare --resample "$tmp/resample.json" --waivers "$tmp/waivers.json"
