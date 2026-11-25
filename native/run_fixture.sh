#!/bin/bash
# Deterministic FIXTURE desk on 8788 (test data, never LIVE; separate *_FIXTURE.sqlite3 database).
set -euo pipefail
cd "$(dirname "$0")"
QTN_PROVIDER=fixture exec python3 -B -m qtn serve "$@"
