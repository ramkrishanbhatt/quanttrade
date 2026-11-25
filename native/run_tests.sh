#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
python3 -W ignore -m unittest discover -s tests -v
for t in tests_js/*.js; do node "$t"; done
