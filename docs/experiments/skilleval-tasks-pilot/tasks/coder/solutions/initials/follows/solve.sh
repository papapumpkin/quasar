#!/bin/sh
set -e
git add -A
git commit -q -m 'Add initials'
python3 tools/quasar.py check textkit initials
