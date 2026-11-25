#!/bin/bash
# QuantTrade daily driver (PAPER only). One file, one word per step:
#   bash qt.sh prep | start | verify | check | eod | stop | holdings | rollback
exec bash "$(dirname "$0")/docs/research/2026-11-05/morning.sh" "$@"
