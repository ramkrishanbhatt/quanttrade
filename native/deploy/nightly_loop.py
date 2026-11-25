"""Nightly loop (HOSTED-NATIVE-V1). Supervisor program `nightly`; runs `python -m qtn.nightly` once per session day.

Runs only when ALL hold (checked every 5 min):
  - today is a session day (same calendar as the session clock, data/nse_holidays.json);
  - IST time is 16:10-23:30 (after the clock's 15:45 close; long before the 08:40 start);
  - Supervisor shows BOTH native and mast stopped (STOPPED/EXITED/FATAL) - VACUUM needs the database to itself;
  - today's done marker data/learn/nightly/done_<day> is absent and fewer than 3 attempts were made today.
Command (order fixed in release v2026.11.1): exit-sprint replay for today -> learn (DAILY_LEARN_V1 + LEARN_V1) ->
backup to /backup/quanttrade + restore check -> prune (only after verification) -> VACUUM -> keep 7 sets.
The outcome of every attempt is printed (nightly.log) and kept in data/learn/nightly/<timestamp>.json.
"""
import json
import subprocess
import sys
import time
from datetime import time as dtime
from pathlib import Path
import importlib.util as _u

_s = _u.spec_from_file_location("opsstate", Path(__file__).with_name("opsstate.py"))
ops = _u.module_from_spec(_s)
_s.loader.exec_module(ops)

WINDOW = (dtime(16, 10), dtime(23, 30))
MAX_ATTEMPTS = 3
POLL_S = 300
STOPPED = {"STOPPED", "EXITED", "FATAL"}
CMD = [sys.executable, "-B", "-m", "qtn.nightly", "--sprint", "--learn-v1", "--backup-dest", "/backup/quanttrade", "--keep-backups", "7", "--vacuum"]


def due(now, cal, table, marker_dir):
    """(run?, reason). Pure apart from reading the marker files."""
    day = now.date()
    if not cal.is_session_day(day):
        return False, "not a session day"
    if not (WINDOW[0] <= now.time() <= WINDOW[1]):
        return False, "outside 16:10-23:30"
    if (marker_dir / ("done_%s" % day)).exists():
        return False, "already done"
    att = marker_dir / ("attempts_%s" % day)
    n = int(att.read_text() or 0) if att.exists() else 0
    if n >= MAX_ATTEMPTS:
        return False, "attempt limit reached"
    if table is None:
        return False, "supervisor status unknown"
    states = {p: (table.get(p) or {}).get("state") if isinstance(table.get(p), dict) else table.get(p) for p in ops.PROGRAMS}
    if not all(s in STOPPED for s in states.values()):
        return False, "app still running: %s" % states
    return True, "due (attempt %d)" % (n + 1)


def step(now=None, cal=None, status=ops.status, run=subprocess.run, marker_dir=None):
    now = now or ops.ist_now()
    cal = cal or ops.Calendar()
    marker_dir = marker_dir or (ops.DATA / "learn" / "nightly")
    marker_dir.mkdir(parents=True, exist_ok=True)
    ok, why = due(now, cal, status(), marker_dir)
    if not ok:
        return why
    att = marker_dir / ("attempts_%s" % now.date())
    n = (int(att.read_text() or 0) if att.exists() else 0) + 1
    att.write_text(str(n))
    r = run(CMD, cwd="/app", capture_output=True, text=True, timeout=3 * 3600)
    print(json.dumps({"at": now.isoformat(), "attempt": n, "exit": r.returncode, "out": (r.stdout or "")[-2000:],
                      "err": (r.stderr or "")[-1000:]}), flush=True)
    if r.returncode == 0:
        (marker_dir / ("done_%s" % now.date())).write_text(now.isoformat())
        return "DONE"
    return "FAILED"


def main():
    while True:
        try:
            step()
        except Exception as e:                       # never die silently; Supervisor restarts us if we exit
            print("nightly loop error: %s: %s" % (type(e).__name__, e), flush=True)
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
