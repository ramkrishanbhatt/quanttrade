#!/bin/bash
# Start QuantTrade Next (PAPER ONLY) on 127.0.0.1:8788. Legacy stays on 8787.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] || { echo "Create .env from .env.example first (Upstox API key/secret)."; exit 1; }
exec python3 -B -m qtn serve "$@"
