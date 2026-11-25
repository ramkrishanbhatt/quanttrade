#!/bin/bash
# HOSTED-NATIVE-V1: prepare the server bind-mount layout for the container user (uid 10001). Run with sudo from the
# repository checkout. Creates directories and an EMPTY secrets file only; it never writes a token or passcode.
#   sudo bash deploy/prepare_host.sh
# Then fill deploy/secrets.env (keep chmod 600), copy deploy/app.env.example to deploy/app.env, and run:
#   sudo python3 deploy/preflight.py
set -euo pipefail
R=/srv/quanttrade
install -d -m 0750 -o 10001 -g 10001 "$R/data" "$R/backup"
HERE="$(cd "$(dirname "$0")" && pwd)"
[ -e "$HERE/secrets.env" ] || install -m 0600 "$HERE/secrets.env.example" "$HERE/secrets.env"
chmod 600 "$HERE/secrets.env"
[ -e "$HERE/app.env" ] || install -m 0644 "$HERE/app.env.example" "$HERE/app.env"
echo "Layout ready under $R. Fill $HERE/secrets.env, review $HERE/app.env, then run deploy/preflight.py."
