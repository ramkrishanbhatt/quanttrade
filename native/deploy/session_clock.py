"""Session lifecycle (NATIVE-CONTAINER-V1 r3; Astra R4, r2 C1-C3). Runs inside deploy/controller.py.

Native binds one process to its start-up date (Desk.status -> "SESSION CLOSED", last_error "bound to session X").
A container left running overnight therefore looks healthy but never evaluates the next day. This clock:

  session day (weekday, not in data/nse_holidays.json), 08:40-15:45 IST:
     - a program STARTING/BACKOFF            -> wait (no new command); alert once if still not up after START_GRACE_S
     - Native running but bound to an older day -> stop mast (idempotent), restart native, start mast  (ROLLED_OVER)
     - Native or MAST not running             -> start the missing ones, native first                 (STARTED)
     The FIRST start/rollover of the day is the scheduled action. Every later one is a RETRY: it needs the shared
     persisted daily budget (opsstate.MAX_ATTEMPTS, also used by watchdog restarts) and the persisted backoff
     (watchdog.next_at). Exhausted -> HELD_LIMIT (alert once); the hold survives controller/container restarts.
  session day, from 15:45 IST:
     - wait for the app's own EOD (health eod_written) until 16:30, run tools/eod_check.py ONCE (result kept apart
       from shutdown), then stop mast and native INDEPENDENTLY (an already-stopped program is success without a
       command; a failed stop is re-checked against the process table, never assumed), then VERIFY both are in a
       stopped state before recording the day closed. A failed close is retried with backoff, bounded
       (MAX_CLOSE_ATTEMPTS), alerted, and never recorded as closed.
  non-session day: never starts anything (IDLE); a process bound to an old day is rolled over on the next session.

Only starts Supervisor ACCEPTED are recorded as planned (storm exemption). A day the watchdog stopped for a restart
storm is held. Unreadable or schema-invalid state -> no action + alert (BLOCKED).
"""
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import urlopen

try:
    from . import opsstate as ops
except ImportError:
    import importlib.util as _u
    _s = _u.spec_from_file_location("opsstate", Path(__file__).with_name("opsstate.py"))
    ops = _u.module_from_spec(_s)
    _s.loader.exec_module(ops)

BOUND = re.compile(r"bound to session (\d{4}-\d{2}-\d{2})")
STOPPED_STATES = {"STOPPED", "EXITED", "FATAL"}
WAIT_STATES = {"STARTING", "BACKOFF", "STOPPING"}
START_GRACE_S = 300
MAX_CLOSE_ATTEMPTS, CLOSE_BACKOFF_S = 3, 300


def health(base="http://127.0.0.1:8788"):
    """Health JSON (200 or 503), or None when unreachable."""
    try:
        with urlopen(base + "/api/health", timeout=5) as r:
            return json.loads(r.read())
    except Exception as e:
        body = getattr(e, "read", None)
        try:
            return json.loads(body()) if body else None
        except Exception:
            return None


def run_eod(day):
    return subprocess.run([sys.executable, "-B", "tools/eod_check.py", "--session", day, "--print"],
                          cwd=str(ops.DATA.parent), capture_output=True, text=True, timeout=900, check=False)


def bound_day(h):
    m = BOUND.search((h or {}).get("last_error") or "")
    return m.group(1) if m else None


class SessionClock:
    def __init__(self, clock=ops.ist_now, health=health, status=ops.status, sup=ops.supervisorctl, eod=run_eod,
                 calendar=None, notify=None, state_path=None):
        self.clock, self.health, self.status, self.sup, self.eod = clock, health, status, sup, eod
        self.calendar = calendar or ops.Calendar()
        self._notify = notify or (lambda kind, now, **d: print(json.dumps(dict(kind=kind, at=now.isoformat(), **d)),
                                                                flush=True))
        self.state_path = state_path or ops.STATE_FILE

    def notify(self, kind, now, **d):
        try:
            self._notify(kind, now, **d)
        except Exception as e:                                   # alert sink failure must not stop the lifecycle
            print(json.dumps(dict(kind=kind, at=now.isoformat(), alert_error=type(e).__name__, **d)), flush=True)

    def _once(self, c, key, kind, now, **d):
        if key not in c["alerted"]:
            c["alerted"].append(key)
            self.notify(kind, now, **d)
            return True
        return False

    def _cmd(self, *args):
        try:
            r = self.sup(*args)
        except (subprocess.SubprocessError, OSError):
            return False
        return getattr(r, "returncode", 1) == 0

    def _state(self, table, name):
        return ((table or {}).get(name) or {}).get("state")

    def _stop(self, name, table):
        """Idempotent stop: already stopped -> True with no command; a failed command is re-checked, never assumed."""
        if self._state(table, name) in STOPPED_STATES:
            return True
        if self._cmd("stop", name):
            return True
        return self._state(self.status(), name) in STOPPED_STATES

    def _save(self, st, now):
        try:
            ops.save_state(st, self.state_path)
            return True
        except OSError as e:
            self.notify("CLOCK_STATE_UNWRITABLE", now, error=type(e).__name__)
            return False

    def _record(self, st, now, outcome):
        """Post-command bookkeeping. The observed outcome stands; a failed save is reported APART from it."""
        if self._save(st, now):
            return outcome
        self.notify("CLOCK_STATE_UNRECORDED", now, outcome=outcome)
        return outcome + "_UNRECORDED"

    def _calendar_problem(self, d):
        ref = getattr(self.calendar, "refresh", None)
        if ref:
            ref()
        prob = getattr(self.calendar, "problem", None)
        if prob:
            return prob(d)
        return "missing" if getattr(self.calendar, "missing", False) else None

    def step(self):
        now = self.clock()
        day = now.date().isoformat()
        cal_problem = self._calendar_problem(now.date())
        if not self.calendar.is_session_day(now.date()) or now.time() < ops.START_AT:
            return "IDLE"
        try:
            st = ops.load_state(self.state_path)
        except ops.StateError as e:
            self.notify("CLOCK_STATE_INVALID", now, error=str(e)[:200])
            return "BLOCKED"
        w, c = ops.watchdog_day(st, day), ops.clock_day(st, day)
        if cal_problem and self._once(c, "calendar", "HOLIDAY_CALENDAR_PROBLEM", now, problem=cal_problem,
                                      assumption="every weekday is a session day"):
            if not self._save(st, now):
                return "BLOCKED"
        if now.time() < ops.CLOSE_AT:
            return self._session(now, day, st, w, c)
        return self._close(now, day, st, c)

    # -- 08:40-15:45 ---------------------------------------------------------------------------------------------
    def _session(self, now, day, st, w, c):
        if w["storm_hold"]:                                       # storm: no start/rollover today, whatever the
            return "HELD_STORM"                                   # shutdown progress (the watchdog drives that)
        table = self.status()
        if table is None:
            return "UNKNOWN_STATUS"
        states = {n: self._state(table, n) for n in ops.PROGRAMS}
        if any(s in WAIT_STATES for s in states.values()):
            if c["start_wait_since"] is None:
                c["start_wait_since"] = now.isoformat()
                return "WAIT_START" if self._save(st, now) else "BLOCKED"
            waited = (now - datetime.fromisoformat(c["start_wait_since"])).total_seconds()
            if waited > START_GRACE_S and self._once(c, "start_stuck", "SESSION_START_STUCK", now, states=states):
                self._save(st, now)
            return "WAIT_START"
        if c["start_wait_since"] is not None:
            c["start_wait_since"] = None
            if not self._save(st, now):
                return "BLOCKED"
        running = {n for n, s in states.items() if s == "RUNNING"}
        stale = bound_day(self.health()) if "native" in running else None
        rollover = bool(stale and stale != day)
        missing = [n for n in ops.PROGRAMS if n not in running]
        if not rollover and not missing:
            return "IN_SESSION"
        if c["initial_done"]:                                     # a RETRY: shared budget + backoff
            if ops.budget_left(w) <= 0:
                if self._once(c, "retry_limit", "SESSION_RETRY_LIMIT", now, attempts=w["attempts"],
                              missing=missing, rollover=rollover):
                    self._save(st, now)
                return "HELD_LIMIT"
            if ops.in_backoff(w, now):
                return "RETRY_BACKOFF"
            ops.take_attempt(w, now)
        else:                                                     # the scheduled first action of the day
            c["initial_done"] = True
            w["next_at"] = (now + timedelta(seconds=ops.RETRY_BACKOFF_S[0])).isoformat()
        if not self._save(st, now):                               # persist the attempt BEFORE acting
            return "BLOCKED"
        accepted = []
        if rollover:
            mast_stopped = self._stop("mast", table)              # not a precondition for restarting native
            ok = self._cmd("restart", "native")
            if ok:
                accepted.append("native")
                ok = self._cmd("start", "mast")
                if ok:
                    accepted.append("mast")
            outcome = "ROLLED_OVER" if ok else "ROLLOVER_FAILED"
            detail = dict(from_day=stale, to_day=day, mast_stopped_first=mast_stopped)
        else:
            ok = True
            for n in missing:                                     # native first; stop at the first failure
                if not self._cmd("start", n):
                    ok = False
                    break
                accepted.append(n)
            outcome = "STARTED" if ok else "START_FAILED"
            detail = dict(programs=missing)
        for n in accepted:                                        # storm exemption only for ACCEPTED commands
            c["planned_starts"][n] = c["planned_starts"].get(n, 0) + 1
        self.notify("SESSION_" + outcome, now, accepted=accepted, attempts=w["attempts"], **detail)
        return self._record(st, now, outcome)

    # -- from 15:45 ----------------------------------------------------------------------------------------------
    def _close(self, now, day, st, c):
        if c["closed"]:
            return "IDLE"
        if not c["eod_done"]:
            h = self.health()
            if h is not None and not h.get("eod_written") and now.time() < ops.EOD_GIVE_UP_AT:
                return "WAIT_EOD"
            try:
                r = self.eod(day)
                c["eod_result"] = getattr(r, "returncode", None)
            except (subprocess.SubprocessError, OSError) as e:
                c["eod_result"] = type(e).__name__
            c["eod_done"] = True
            if not self._save(st, now):
                return "BLOCKED"
            self.notify("EOD_CHECK_DONE", now, eod_check=c["eod_result"], app_eod_written=bool(h and h.get("eod_written")))
        if c["close_attempts"] >= MAX_CLOSE_ATTEMPTS:
            if self._once(c, "close_limit", "SESSION_CLOSE_LIMIT", now, attempts=c["close_attempts"]):
                self._save(st, now)
            return "CLOSE_HELD"
        if c["close_next_at"] and now < datetime.fromisoformat(c["close_next_at"]):
            return "CLOSE_BACKOFF"
        table = self.status()
        if table is None:
            return "UNKNOWN_STATUS"
        c["close_attempts"] += 1
        c["close_next_at"] = (now + timedelta(seconds=CLOSE_BACKOFF_S)).isoformat()
        if not self._save(st, now):
            return "BLOCKED"
        res = {n: self._stop(n, table) for n in ("mast", "native")}   # independent: one failure never skips the other
        after = self.status()
        final = {n: self._state(after, n) for n in ops.PROGRAMS}
        if all(s in STOPPED_STATES for s in final.values()):
            c["closed"] = True
            self.notify("SESSION_CLOSED", now, eod_check=c["eod_result"], stops=res, states=final)
            return self._record(st, now, "CLOSED")
        self.notify("SESSION_CLOSE_FAILED", now, attempt=c["close_attempts"], stops=res, states=final)
        return self._record(st, now, "CLOSE_FAILED")
