#!/bin/bash
# HOSTED-NATIVE-V1: download the server's learn history (DAILY_LEARN_V1 files) to this Mac for analysis.
#   bash tools/pull_learn.sh https://<your-name>.duckdns.org [~/Documents/QuantTrade_learn]
# Asks for the OWNER passcode (typed, never stored, never echoed). Saves a dated zip and unpacks it; files are
# append-only on the server, so re-running just refreshes the copy. Same as the "Learn history" button on the desk.
set -euo pipefail
URL="${1:?usage: pull_learn.sh https://host [dest-dir]}"
DEST="${2:-$HOME/Documents/QuantTrade_learn}"
mkdir -p "$DEST"
JAR="$(mktemp)"; trap 'rm -f "$JAR"' EXIT
read -r -s -p "Owner passcode: " CODE; echo
code=$(curl -sS -o /dev/null -w '%{http_code}' -c "$JAR" --data-urlencode "passcode=$CODE" "$URL/login")
unset CODE
[ "$code" = "302" ] || { echo "login failed (HTTP $code)"; exit 1; }
ZIP="$DEST/quanttrade_learn_$(date +%Y%m%d_%H%M).zip"
curl -sS -f -b "$JAR" -o "$ZIP" "$URL/api/learn/export.zip"
unzip -oq "$ZIP" -d "$DEST"
echo "saved $ZIP and unpacked to $DEST/learn ($(ls "$DEST/learn" | grep -c '\.json$') learn files)"
