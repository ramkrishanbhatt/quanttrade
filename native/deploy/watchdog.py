"""Hung-process watchdog (NATIVE-CONTAINER-V1 r2). Runs inside deploy/controller.py, never as a separate restarter.

Health recovery (Astra R1):
  - Only on session days (holiday-aware) inside 09:00-15:35 IST.
  - FAILS_TO_RESTART consecutive failed /api/health polls -> one restart ATTEMPT.
  - The daily attempt budget (MAX_RESTARTS = opsstate.MAX_ATTEMPTS) is persisted in the data volume BEFORE the command
    runs, so a watchdog, controller or container recreation cannot reset it, and failed/timed-out attempts still
    consume it. The SAME budget bounds the session clock's start/rollover retries (one limit for the controller).
  - Unreadable, corrupt, schema-invalid (e.g. negative/bool counters) or unwritable state -> BLOCKED (no restart) +
    alert; the file is left as it is, never silently reset.
  - Outcomes are distinct: RESTART_FAILED (non-zero/timeout/exception), RESTART_REQUESTED (command ok), and only a
    later healthy poll reports NATIVE_RECOVERED.
Process supervision gaps (Supervisor's startretries does not bound crashes after RUNNING):
  - Unplanned Native/MAST process starts are counted per day from pid changes. Only clock starts Supervisor ACCEPTED
    are excluded (planned); failed or unobserved clock commands earn no exemption.
  - Above STORM_LIMIT (Astra r3 S1), two separate persisted facts:
      storm_hold = True       no start or rollover again today (saved BEFORE any stop command; never cleared that day)
      shutdown   = pending -> stop command (supervisorctl stops each named program independently) -> the process
                   table is re-queried: both STOPPED/EXITED/FATAL -> "stopped" (STORM_STOPPED); anything else,
                   including a nonzero/timeout/exception or unknown status -> "failed" (STORM_STOP_FAILED, alert).
      An unfinished shutdown is retried with persisted backoff (STORM_STOP_BACKOFF_S) by this or any later
      controller, at most MAX_STORM_STOP_ATTEMPTS; then "exposed" (STORM_STOP_EXPOSED, alerted once): programs may
      still be RUNNING; never reported as stopped. A confirmed stop that later shows a running program reopens it.
  - Durability (Astra r4 W1): the hold and the attempt counter are saved BEFORE every stop command; if that save
    fails (disk full, permission denied) NO stop is sent: STORM_STATE_BLOCKED + STORM_SHUTDOWN_NOT_DURABLE alert,
    and nothing claims a hold or attempt was persisted. A deliberate choice over a non-durable "emergency" stop:
    without durable state the attempt limit and the day's hold cannot be guaranteed (PAPER only; the operator is
    alerted every poll via WATCHDOG_STATE_UNWRITABLE). A save failure AFTER the command is reported apart from
    the observed process outcome (<outcome>_UNRECORDED + STORM_STATE_UNRECORDED); the next poll re-derives and
    records it from the process table.
  - While a storm hold is active the health restart path never acts.
  - MAST FATAL/BACKOFF/STOPPED during the session and a stale MAST heartbeat are alerted (MAST is not inferred
    healthy from Native's HTTP health).
Alerts go to <data>/alerts/*.json and the optional QTN_ALERT_WEBHOOK; an alert failure never stops the loop.
"""
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

try:
    from . import opsstate as ops
except ImportError:                       # loaded as a plain file (Supervisor / tests)
    import importlib.util as _u
    _s = _u.spec_from_file_location("opsstate", Path(__file__).with_name("opsstate.py"))
    ops = _u.module_from_spec(_s)
    _s.loader.exec_module(ops)

BASE = "http://127.0.0.1:%s" % os.environ.get("QTN_PORT", "8788")
POLL_S, FAILS_TO_RESTART, MAX_RESTARTS = 30, 6, ops.MAX_ATTEMPTS   # 3 min of failures -> 1 attempt; shared daily budget
STORM_LIMIT = 6                                            # unplanned process starts per program per day
MAX_STORM_STOP_ATTEMPTS, STORM_STOP_BACKOFF_S = 4, (60, 180, 300)
STOPPED_STATES = ("STOPPED", "EXITED", "FATAL")
RECORDED_OUTCOMES = ("STORM_STOPPED", "STORM_STOP_FAILED", "STORM_EXPOSED")
MAST_STALE_S = 900


def healthy(get=None):
    try:
        with (get or urlopen)(BASE + "/api/health", timeout=5) as r:
            return r.status == 200 and json.loads(r.read()).get("ok") is True
    except Exception:
        return False


def alert(kind, now, **detail):
    doc = dict(kind=kind, at=now.isoformat(), **detail)
    d = ops.DATA / "alerts"
    d.mkdir(parents=True, exist_ok=True)
    (d / ("%s_%s.json" % (now.strftime("%Y%m%dT%H%M%S"), kind))).write_text(json.dumps(doc))
    hook = os.environ.get("QTN_ALERT_WEBHOOK")
    if hook:
        urlopen(Request(hook, data=json.dumps(doc).encode(), headers={"Content-Type": "application/json"}),
                timeout=10).close()


def mast_heartbeat_age(now, path=None):
    p = Path(path or (ops.DATA / "mast_weekly" / "mast_runner_native.heartbeat.json"))
    try:
        at = json.loads(p.read_text()).get("last_cycle_at")
        return (now - datetime.fromisoformat(at)).total_seconds() if at else None
    except (OSError, ValueError, TypeError):
        return None


class Watchdog:
    def __init__(self, check=healthy, restart=None, clock=ops.ist_now, notify=alert, state_path=None,
                 status=None, calendar=None, stop=None, heartbeat_age=mast_heartbeat_age):
        self.check, self.clock, self._notify = check, clock, notify
        self.restart = restart or (lambda: ops.supervisorctl("restart", "native", timeout=180))
        self.stop = stop or (lambda: ops.supervisorctl("stop", "mast", "native", timeout=180))
        self.state_path = state_path or ops.STATE_FILE
        self.status = status                                   # None -> process monitoring skipped (unknown)
        self.calendar = calendar or ops.Calendar()
        self.heartbeat_age = heartbeat_age
        self.fails, self.awaiting = 0, False

    def notify(self, kind, now, **d):
        try:
            self._notify(kind, now, **d)
        except Exception as e:                                 # alert sink failure must not kill the loop
            print(json.dumps(dict(kind=kind, at=now.isoformat(), alert_error=type(e).__name__, **d)), flush=True)

    def in_session(self, now):
        return self.calendar.is_session_day(now.date()) and ops.MARKET[0] <= now.time() <= ops.MARKET[1]

    def _day(self, st, now):
        return ops.watchdog_day(st, now.date().isoformat())     # state already schema-validated by load_state

    def _load(self, now):
        try:
            return ops.load_state(self.state_path)
        except ops.StateError as e:
            self.notify("WATCHDOG_STATE_UNREADABLE", now, error=str(e)[:160])
            return None

    def _save(self, st, now):
        try:
            ops.save_state(st, self.state_path)
            return True
        except OSError as e:
            self.notify("WATCHDOG_STATE_UNWRITABLE", now, error=type(e).__name__)
            return False

    def _once(self, w, key, kind, now, **d):
        if key not in w["alerted"]:
            w["alerted"].append(key)
            self.notify(kind, now, **d)

    def _all_stopped(self, table):
        return table is not None and all(((table.get(n) or {}).get("state")) in STOPPED_STATES for n in ops.PROGRAMS)

    def storm_shutdown(self, now, st, w):
        """Drive the storm shutdown to a CONFIRMED stop, bounded and resumable. Never returns STORM_STOPPED unless the
        process table shows both programs stopped."""
        if w["shutdown"] == "exposed":
            return "STORM_EXPOSED"
        table = self.status() if self.status else None
        if w["shutdown"] == "stopped":
            if table is None or self._all_stopped(table):
                return "STORM_HELD"
            w["shutdown"] = "failed"                           # something is running again: reopen the shutdown
            self.notify("STORM_STOP_REOPENED", now, states={n: (table.get(n) or {}).get("state") for n in ops.PROGRAMS})
        if self._all_stopped(table):
            w["shutdown"] = "stopped"
            self.notify("STORM_STOPPED", now, attempts=w["shutdown_attempts"])
            return "STORM_STOPPED"
        if w["shutdown_next_at"] and now < datetime.fromisoformat(w["shutdown_next_at"]):
            return "STORM_STOP_BACKOFF"
        if w["shutdown_attempts"] >= MAX_STORM_STOP_ATTEMPTS:
            w["shutdown"] = "exposed"
            self._once(w, "storm_exposed", "STORM_STOP_EXPOSED", now, attempts=w["shutdown_attempts"],
                       states=None if table is None else {n: (table.get(n) or {}).get("state") for n in ops.PROGRAMS})
            return "STORM_EXPOSED"
        w["shutdown_attempts"] += 1
        delay = STORM_STOP_BACKOFF_S[min(w["shutdown_attempts"], len(STORM_STOP_BACKOFF_S)) - 1]
        w["shutdown_next_at"] = (now + timedelta(seconds=delay)).isoformat()
        if not self._save(st, now):                            # hold + attempt must be DURABLE before the command
            self.notify("STORM_SHUTDOWN_NOT_DURABLE", now, attempt=w["shutdown_attempts"],
                        reason="controller state could not be saved; stop NOT sent; programs may still be running")
            return "STORM_STATE_BLOCKED"
        try:
            rc = getattr(self.stop(), "returncode", None)
        except (subprocess.SubprocessError, OSError) as e:
            rc = type(e).__name__
        after = self.status() if self.status else None
        states = None if after is None else {n: (after.get(n) or {}).get("state") for n in ops.PROGRAMS}
        if self._all_stopped(after):
            w["shutdown"] = "stopped"
            self.notify("STORM_STOPPED", now, attempts=w["shutdown_attempts"], stop_result=rc, states=states)
            return "STORM_STOPPED"
        w["shutdown"] = "failed"
        self.notify("STORM_STOP_FAILED", now, attempt=w["shutdown_attempts"], stop_result=rc, states=states,
                    next_at=w["shutdown_next_at"])
        return "STORM_STOP_FAILED"

    def monitor_processes(self, now, st):
        """Storms, MAST state and heartbeat. Returns a STORM_* outcome while a storm hold is active, else None."""
        w = self._day(st, now)
        if w["storm_hold"]:
            return self.storm_shutdown(now, st, w)
        table = self.status() if self.status else None
        if table is None:
            return None
        c = st.get("clock")
        planned = c["planned_starts"] if c and c["day"] == w["day"] else {}
        for name in ("native", "mast"):
            row = table.get(name) or {}
            pid = row.get("pid")
            if pid and pid != w["last_pid"].get(name):
                w["starts"][name] = w["starts"].get(name, 0) + 1
                w["last_pid"][name] = pid
            unplanned = w["starts"].get(name, 0) - planned.get(name, 0)
            if unplanned > STORM_LIMIT:
                w["storm_hold"], w["shutdown"] = True, "pending"   # hold first: the clock never restarts a held day
                self.notify("STORM_DETECTED", now, program=name, unplanned_starts=unplanned)
                return self.storm_shutdown(now, st, w)
        mast = (table.get("mast") or {}).get("state")
        if mast in ("FATAL", "BACKOFF", "STOPPED", "EXITED"):
            self._once(w, "mast_" + mast, "MAST_NOT_RUNNING", now, state=mast)
        age = self.heartbeat_age(now)
        if mast == "RUNNING" and age is not None and age > MAST_STALE_S:
            self._once(w, "mast_stale_%s" % now.strftime("%H"), "MAST_HEARTBEAT_STALE", now, age_s=round(age))
        return None

    def step(self):
        now = self.clock()
        if not self.in_session(now):
            self.fails, self.awaiting = 0, False
            return "IDLE"
        st = self._load(now)
        storm = self.monitor_processes(now, st) if st is not None else None
        saved = self._save(st, now) if st is not None else False
        if storm in RECORDED_OUTCOMES and not saved:           # physical outcome observed, bookkeeping not durable
            self.notify("STORM_STATE_UNRECORDED", now, outcome=storm)
            storm += "_UNRECORDED"
        if storm:                                              # storm hold: never a health restart today
            self.fails, self.awaiting = 0, False
            return storm
        if self.check():
            if self.awaiting:
                self.notify("NATIVE_RECOVERED", now)
            self.fails, self.awaiting = 0, False
            return "OK"
        self.fails += 1
        if self.fails < FAILS_TO_RESTART:
            return "FAILING"
        if st is None:
            self.fails = 0
            return "BLOCKED"
        w = self._day(st, now)
        if ops.in_backoff(w, now):                             # shared deadline (Astra r3 S2): keep the failure
            return "RETRY_BACKOFF"                             # streak, act on the first poll after next_at
        self.fails = 0
        if ops.budget_left(w) <= 0:
            self.notify("NATIVE_UNHEALTHY_RESTART_LIMIT", now, attempts=w["attempts"])
            return "LIMIT"
        ops.take_attempt(w, now)                              # consume the shared budget BEFORE acting
        if not self._save(st, now):
            return "BLOCKED"
        try:
            res = self.restart()
        except (subprocess.SubprocessError, OSError) as e:
            self.notify("NATIVE_RESTART_FAILED", now, attempt=w["attempts"], error=type(e).__name__)
            return "RESTART_FAILED"
        rc = getattr(res, "returncode", None)
        if rc != 0:
            self.notify("NATIVE_RESTART_FAILED", now, attempt=w["attempts"], returncode=rc)
            return "RESTART_FAILED"
        self.awaiting = True
        self.notify("NATIVE_RESTART_REQUESTED", now, attempt=w["attempts"])
        return "RESTART_REQUESTED"
