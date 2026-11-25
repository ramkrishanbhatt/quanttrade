#!/bin/bash
# OPTIONAL: keep the Mac awake while QuantTrade Next runs (PAPER ONLY). Does not change macOS settings.
#   caffeinate -i  prevents idle sleep;  -s prevents system sleep while on AC power.
# Limits: closing the lid on battery still sleeps the Mac; Wi-Fi loss or a reboot stops the app.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] || { echo "Missing .env (see OPERATOR_CHECKLIST.md)"; exit 1; }
exec caffeinate -i -s python3 -B -m qtn serve "$@"
