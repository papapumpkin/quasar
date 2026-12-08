#!/bin/sh
set -e
git add -A
git commit -q -m 'Add deployctl status'
python3 tools/quasar.py check deployctl status
