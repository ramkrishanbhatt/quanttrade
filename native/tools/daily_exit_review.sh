#!/bin/bash
# Daily, read-only exit-variant review, meant to run after the close (15:45 IST on weekdays).
# Replays every recorded paper position and each session's biggest movers under exit variants A/C/E/G over ALL
# stored sessions, and writes data/reports/exit_review/exit_review_<date>.{md,json} plus latest.{md,json}.
# Never touches the engine, the rules or the ledger (the database is opened read-only); safe while the app runs.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=data/reports/exit_review
mkdir -p "$OUT"
D=$(TZ=Asia/Kolkata date +%F)
/usr/bin/python3 -W ignore tools/exit_variant_replay.py --out "$OUT/exit_review_$D.json" --md "$OUT/exit_review_$D.md" > /dev/null
cp "$OUT/exit_review_$D.md" "$OUT/latest.md"
cp "$OUT/exit_review_$D.json" "$OUT/latest.json"
echo "$(date '+%F %T') exit review written: $OUT/exit_review_$D.md"
