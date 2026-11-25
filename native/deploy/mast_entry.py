"""Container launcher for the Native MAST worker (NATIVE-CONTAINER-V1). The runner code is unchanged.

Same readiness contract as docs/research/2026-11-05/mast_runner.py (which hard-codes Mac paths):
  health ok + bootstrap ready + live broker execution OFF, and at least one probe quote with status OK, ltp > 0 and
  receive age <= 120 s. Then run `python -B -m qtn.mast_weekly run`, echo its output and keep the same heartbeat file
  (<data>/mast_weekly/mast_runner_native.heartbeat.json). Single instance: exclusive flock held for the runner's life.
Exit code is the runner's; Supervisor restarts with bounded retries. Not ready after the deadline -> exit 3.
"""
import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(os.environ.get("QTN_APP_ROOT", "/app"))
STATE = ROOT / "data" / "mast_weekly"
BASE = "http://127.0.0.1:%s" % os.environ.get("QTN_PORT", "8788")
PROBES = ("RELIANCE", "HDFCBANK", "INFY")
CMD = [sys.executable, "-B", "-m", "qtn.mast_weekly", "run"]


def _get(url, timeout=5.0):
    with urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


def native_ready(base=BASE, max_recv_age=120.0, now=None, get=_get):
    now = now or datetime.now(IST)
    try:
        h = get(base + "/api/health")
        if h.get("live_broker_execution"):
            return False, "live_broker_execution is ON"
        if not h.get("ok") or (h.get("bootstrap") or {}).get("stage") != "ready":
            return False, "health not ok/ready"
        q = get(base + "/api/quotes?" + urlencode({"symbols": ",".join(PROBES)})).get("quotes") or {}
    except Exception as e:
        return False, "request failed: %s" % type(e).__name__
    for sym in PROBES:
        x = q.get(sym) or {}
        try:
            age = (now - datetime.fromisoformat(x["recv"])).total_seconds()
        except Exception:
            continue
        if x.get("status") == "OK" and (x.get("ltp") or 0) > 0 and -5 <= age <= max_recv_age:
            return True, "%s quote OK, received %.0f s ago" % (sym, age)
    return False, "no fresh probe quote"


def wait_ready(check=native_ready, deadline_s=5400.0, poll_s=10.0, clock=time.monotonic, sleep=time.sleep):
    start = clock()
    while True:
        ok, why = check()
        if ok:
            print("native ready: %s" % why, flush=True)
            return True
        if clock() - start >= deadline_s:
            print("STOP: native not ready (%s); MAST runner not started" % why, flush=True)
            return False
        sleep(poll_s)


def _write(path, doc):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(doc))
    tmp.replace(path)


def main():
    STATE.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(STATE / "mast_runner_native.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another MAST runner holds the lock; exiting", flush=True)
        return 2
    if not wait_ready():
        return 3
    hb = STATE / "mast_runner_native.heartbeat.json"
    doc = {"runner": "native", "launcher": "deploy/mast_entry.py", "last_ok_at": None, "last_cycle_at": None,
           "last_cycle_status": None, "cycles": 0, "ok_cycles": 0}
    child = subprocess.Popen(CMD, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                             pass_fds=(fd,))
    doc["child_pid"] = child.pid
    _write(hb, doc)
    try:
        for line in child.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict) or not ("status" in obj or "cycle_error" in obj):
                continue
            at = datetime.now(IST).isoformat()
            ok = obj.get("status") == "OK" and "cycle_error" not in obj
            doc.update(last_cycle_at=at, last_cycle_status=obj.get("status") or "CYCLE_ERROR", cycles=doc["cycles"] + 1)
            if ok:
                doc.update(last_ok_at=at, ok_cycles=doc["ok_cycles"] + 1)
            _write(hb, doc)
        return child.wait()
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(30)
            except subprocess.TimeoutExpired:
                child.kill()


if __name__ == "__main__":
    sys.exit(main())
