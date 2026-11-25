#!/bin/bash
# QuantTrade Native (Upstox, PAPER ONLY) on this Mac — one command.
#   bash native.sh            same as "up"
#   bash native.sh up         start Native (8788) + MAST weekly runner in the background, keep the Mac awake
#   bash native.sh down       graceful stop (Ctrl+C equivalent: lets the app flush its ledger)
#   bash native.sh restart
#   bash native.sh status     processes, health, disk
#   bash native.sh logs       follow both logs
#   bash native.sh sprint [YYYY-MM-DD|all]   exit-sprint shadow replay (NATIVE_EXIT_LAB_V1), read-only; default today
#   bash native.sh learn  [YYYY-MM-DD|all]   pattern learning (LEARN_V1), read-only; default latest closed session
#   bash native.sh synccheck [other.json]    SYNC_CHECK_V1: this Mac vs deploy/release_manifest.json (and vs another
#                                            machine's manifest if given); writes data/sync_check/manifest_latest.json
# Logs: logs/native.log, logs/mast.log.  Upstox sign-in (owner only): http://127.0.0.1:8788/auth/login
set -uo pipefail
cd "$(dirname "$0")"
N="$PWD"; L="$N/logs"; mkdir -p "$L"
# PY314_RUNTIME_V1 (release v2026.11.1): Native, MAST, sprint, learn and synccheck run on CPython 3.14 only.
# Resolution: python.org framework install, else python3.14 on PATH; it must report 3.14 or nothing starts.
# Never a silent fall back to /usr/bin/python3. Rollback (owner decision only): PY=/usr/bin/python3 bash native.sh up
PY314_FRAMEWORK=/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14
PY="${PY:-}"
PY_ROLLBACK=0
is314() { [ -n "$1" ] && [ -x "$1" ] && "$1" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 14) else 1)' 2>/dev/null; }
NATIVE_PAT="qtn serve"; MAST_PAT="mast_runner.py native"

pids()      { pgrep -f "$1" | grep -v "^$$\$" || true; }
listening() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }
health()    { curl -sf -m 5 http://127.0.0.1:8788/api/health; }
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$*"; }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$*"; }
die()  { printf '  \033[31mFAIL\033[0m %s\n' "$*"; exit 1; }

need_py() {  # resolve the 3.14 interpreter once, or refuse
  [ -n "${PY_OK:-}" ] && return 0
  if [ -n "$PY" ]; then
    is314 "$PY" || { PY_ROLLBACK=1
      printf '  \033[33mROLLBACK\033[0m PY=%s is Python %s, not 3.14 (explicit owner override; synccheck will report runtime.python)\n' \
        "$PY" "$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo '?')"; }
  else
    for c in "$PY314_FRAMEWORK" "$(command -v python3.14 2>/dev/null)"; do is314 "$c" && { PY="$c"; break; }; done
    [ -n "$PY" ] || die "Python 3.14 is required: install it from python.org (expected $PY314_FRAMEWORK) or put a real python3.14 on PATH. Nothing was started. Rollback only by owner decision: PY=/usr/bin/python3 bash native.sh up"
  fi
  PY_OK=1
}

up() {
  need_py
  [ -f .env ] || die "missing .env (Upstox API key/secret); see OPERATOR_CHECKLIST.md"
  if [ -n "$(pids "$NATIVE_PAT")" ]; then ok "Native already running (pid $(pids "$NATIVE_PAT" | tr '\n' ' '))"
  else
    listening 8788 && die "port 8788 is used by another program"
    nohup caffeinate -i -s $PY -B -m qtn serve >>"$L/native.log" 2>&1 &
    echo -n "  starting Native "
    for _ in $(seq 1 90); do health >/dev/null && break; echo -n "."; sleep 2; done; echo
    health >/dev/null || die "Native did not answer within 3 min; see: tail -50 $L/native.log"
    ok "Native up: http://127.0.0.1:8788"
  fi
  if [ -n "$(pids "$MAST_PAT")" ]; then ok "MAST runner already running"
  else
    nohup caffeinate -i -s $PY -B docs/research/2026-11-05/mast_runner.py native >>"$L/mast.log" 2>&1 &
    ok "MAST weekly runner started (waits for a fresh Native quote; log $L/mast.log)"
  fi
  status
  echo "  If the Upstox token expired, sign in once: http://127.0.0.1:8788/auth/login"
}

stop_one() {  # name pattern
  local p; p=$(pids "$2"); [ -z "$p" ] && { ok "$1 not running"; return; }
  kill -INT $p 2>/dev/null
  for _ in $(seq 1 30); do [ -z "$(pids "$2")" ] && { ok "$1 stopped"; return; }; sleep 1; done
  warn "$1 still running after 30 s; sending TERM"; kill -TERM $(pids "$2") 2>/dev/null; sleep 3
  [ -z "$(pids "$2")" ] && ok "$1 stopped" || warn "$1 still alive: pids $(pids "$2")"
}
down() { stop_one "MAST runner" "$MAST_PAT"; stop_one "Native" "$NATIVE_PAT"; }

status() {
  echo "  Native : $( [ -n "$(pids "$NATIVE_PAT")" ] && echo "running (pid $(pids "$NATIVE_PAT" | tr '\n' ' '))" || echo stopped)"
  echo "  MAST   : $( [ -n "$(pids "$MAST_PAT")" ] && echo "running (pid $(pids "$MAST_PAT" | tr '\n' ' '))" || echo stopped)"
  local fmt="$PY"; [ -n "$fmt" ] || for c in "$PY314_FRAMEWORK" "$(command -v python3.14 2>/dev/null)"; do is314 "$c" && { fmt="$c"; break; }; done
  [ -n "$fmt" ] || echo "  health : $(health >/dev/null && echo 'reachable' || echo 'not reachable') (details need Python 3.14)"
  [ -n "$fmt" ] && health | "$fmt" -c "import sys,json
try:
  h=json.load(sys.stdin); print('  health :', ', '.join('%s=%s'%(k,h.get(k)) for k in ('ok','engine','feed_state','session','eod_written') if k in h))
except Exception: print('  health : not reachable')" 2>/dev/null || true
  echo "  disk   : $(df -h /System/Volumes/Data | awk 'NR==2{print $4" free of "$2" ("$5" used)"}')"
}

sprint() {  # read-only replay of the parent's recorded entries under the frozen exit arms; safe while Native runs
  need_py
  local d="${1:-$(TZ=Asia/Kolkata date +%F)}"
  if [ "$d" = "all" ]; then $PY -B tools/exit_sprint.py --all --validate
  else
    [ "$(TZ=Asia/Kolkata date +%F)" = "$d" ] && [ "$(TZ=Asia/Kolkata date +%H%M)" -lt 1535 ] && warn "market session not finished; results for $d are partial"
    $PY -B tools/exit_sprint.py --session "$d"
  fi
  echo "  report: data/reports/exit_sprint/ (summary.md, summary.json, trades.csv)"
}

learn() {  # read-only: re-checks the 23 Nov filters on every completed paper trade; writes data/reports/learn/ only
  need_py
  local d="${1:-}"
  if [ -n "$d" ] && [ "$d" != "all" ] && [ "$(TZ=Asia/Kolkata date +%F)" = "$d" ] && [ "$(TZ=Asia/Kolkata date +%H%M)" -lt 1535 ]; then
    warn "market session not finished; $d is partial"
  fi
  $PY -B tools/learn.py ${d:+"$d"}
}

synccheck() {  # read-only: hashes rules/, Core code, exit-sprint config, trading flags and data policy files
  need_py
  $PY -B tools/sync_check.py verify || return $?
  if [ -n "${1:-}" ]; then $PY -B tools/sync_check.py compare data/sync_check/manifest_latest.json "$1"; fi
}

case "${1:-up}" in
  up|start) up ;;
  down|stop) down ;;
  restart) down; up ;;
  status) status ;;
  logs) tail -n 40 -f "$L/native.log" "$L/mast.log" ;;
  sprint) sprint "${2:-}" ;;
  learn) learn "${2:-}" ;;
  synccheck) synccheck "${2:-}"; exit $? ;;
  *) echo "usage: bash native.sh [up|down|restart|status|logs|sprint [date|all]|learn [date|all]|synccheck [other.json]]"; exit 2 ;;
esac
