"""Shared operations helpers for the container controller (NATIVE-CONTAINER-V1 r2).

- Durable controller state: one JSON file in the mounted data volume, written atomically (tmp + fsync + rename).
  Missing -> empty state (first initialisation). Unreadable JSON, OR valid JSON whose schema is wrong (negative or
  bool counters, bad dates, wrong container types, missing/unknown fields) -> StateError: callers refuse every
  start/restart/stop action and alert; the file is left untouched, never silently reset (Astra r2 C3).
- One shared daily recovery budget (watchdog.attempts): health restarts AND session-clock retries consume it; the
  clock AND the watchdog honour the same persisted backoff deadline (watchdog.next_at; Astra r3 S2). The first
  scheduled start/rollover of the day is not a retry (Astra r2 C2).
- A restart storm sets two separate things (Astra r3 S1): storm_hold (no start again today) and a storm shutdown
  state pending -> failed/stopped/exposed, which is only "stopped" once the process table confirms it.
- Supervisor calls with a timeout; status parsing.
- Session calendar: weekdays minus owner-maintained NSE holidays (data/nse_holidays.json, schema below), re-read when
  the file changes. Missing, malformed or not covering today -> reported (problem), weekday fallback only.
"""
import json
import os
import subprocess
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
DATA = Path(os.environ.get("QTN_DATA_DIR", "/app/data"))
STATE_FILE = DATA / "ops" / "controller_state.json"
SUPERVISOR_CONF = "/app/deploy/supervisord.conf"
MARKET = (dtime(9, 0), dtime(15, 35))          # watchdog health window
START_AT, CLOSE_AT, EOD_GIVE_UP_AT = dtime(8, 40), dtime(15, 45), dtime(16, 30)
MAX_ATTEMPTS = 3                                # shared daily recovery budget (clock retries + health restarts)
RETRY_BACKOFF_S = (120, 300, 600)               # clock retry spacing after the 1st, 2nd, 3rd attempt
PROGRAMS = ("native", "mast")


class StateError(Exception):
    pass


def _is_int(x, lo=0):
    return type(x) is int and x >= lo              # bool is excluded on purpose


def _is_date(x):
    try:
        return isinstance(x, str) and len(x) == 10 and date.fromisoformat(x).isoformat() == x
    except ValueError:
        return False


def _is_dt(x):
    try:
        return isinstance(x, str) and datetime.fromisoformat(x).tzinfo is not None
    except ValueError:
        return False


def _counts(x, lo=0):
    return isinstance(x, dict) and all(isinstance(k, str) and _is_int(v, lo) for k, v in x.items())


def _strs(x):
    return isinstance(x, list) and all(isinstance(v, str) for v in x)


SHUTDOWN_STATES = (None, "pending", "failed", "stopped", "exposed")
WATCHDOG_SCHEMA = {"day": _is_date, "attempts": _is_int, "next_at": lambda x: x is None or _is_dt(x),
                   "starts": _counts, "last_pid": lambda x: _counts(x, 1),
                   "storm_hold": lambda x: type(x) is bool,                       # no start again today
                   "shutdown": lambda x: x in SHUTDOWN_STATES,                    # storm shutdown progress
                   "shutdown_attempts": _is_int, "shutdown_next_at": lambda x: x is None or _is_dt(x),
                   "alerted": _strs}
CLOCK_SCHEMA = {"day": _is_date, "initial_done": lambda x: type(x) is bool, "planned_starts": _counts,
                "start_wait_since": lambda x: x is None or _is_dt(x), "eod_done": lambda x: type(x) is bool,
                "eod_result": lambda x: x is None or type(x) in (int, str), "close_attempts": _is_int,
                "close_next_at": lambda x: x is None or _is_dt(x), "closed": lambda x: type(x) is bool,
                "alerted": _strs}
SCHEMAS = {"watchdog": WATCHDOG_SCHEMA, "clock": CLOCK_SCHEMA}


def validate_state(doc):
    """-> list of problems (empty = valid). Every section present must be complete and well typed."""
    if not isinstance(doc, dict):
        return ["state is not an object"]
    probs = ["unknown section: %s" % k for k in doc if k not in SCHEMAS]
    for name, schema in SCHEMAS.items():
        if name not in doc:
            continue
        sec = doc[name]
        if not isinstance(sec, dict):
            probs.append("%s is not an object" % name)
            continue
        probs += ["%s.%s missing" % (name, k) for k in schema if k not in sec]
        probs += ["%s.%s unknown" % (name, k) for k in sec if k not in schema]
        probs += ["%s.%s invalid: %r" % (name, k, sec[k])[:160] for k, ok in schema.items() if k in sec and not ok(sec[k])]
    return probs


def load_state(path=None):
    """{} when absent (first initialisation); StateError for unreadable OR schema-invalid state (never reset)."""
    p = Path(path or STATE_FILE)
    if not p.exists():
        return {}
    try:
        doc = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        raise StateError("%s: %s" % (type(e).__name__, e))
    probs = validate_state(doc)
    if probs:
        raise StateError("; ".join(probs)[:400])
    return doc


def watchdog_day(st, day):
    """Today's watchdog/budget record. A validated prior-day record is replaced by a fresh one; nothing else is."""
    w = st.get("watchdog")
    if not w or w["day"] != day:
        w = {"day": day, "attempts": 0, "next_at": None, "starts": {}, "last_pid": {}, "storm_hold": False,
             "shutdown": None, "shutdown_attempts": 0, "shutdown_next_at": None, "alerted": []}
        st["watchdog"] = w
    return w


def clock_day(st, day):
    c = st.get("clock")
    if not c or c["day"] != day:
        c = {"day": day, "initial_done": False, "planned_starts": {}, "start_wait_since": None, "eod_done": False,
             "eod_result": None, "close_attempts": 0, "close_next_at": None, "closed": False, "alerted": []}
        st["clock"] = c
    return c


def budget_left(w):
    return MAX_ATTEMPTS - w["attempts"]


def in_backoff(w, now):
    """True while the shared persisted retry deadline (set by the clock OR the watchdog) has not passed."""
    return bool(w["next_at"]) and now < datetime.fromisoformat(w["next_at"])


def take_attempt(w, now):
    """Consume one shared recovery attempt (caller saves BEFORE acting). Returns the attempt number."""
    w["attempts"] += 1
    w["next_at"] = (now + timedelta(seconds=RETRY_BACKOFF_S[min(w["attempts"], len(RETRY_BACKOFF_S)) - 1])).isoformat()
    return w["attempts"]


def save_state(doc, path=None):
    p = Path(path or STATE_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w") as f:
        f.write(json.dumps(doc, sort_keys=True))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def supervisorctl(*args, timeout=120):
    return subprocess.run(["supervisorctl", "-c", SUPERVISOR_CONF] + list(args), capture_output=True, text=True,
                          timeout=timeout, check=False)


def parse_status(text):
    """`supervisorctl status` lines -> {name: {"state": STATE, "pid": int|None}}."""
    out = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        pid = None
        if "pid" in parts:
            try:
                pid = int(parts[parts.index("pid") + 1].rstrip(","))
            except (ValueError, IndexError):
                pid = None
        out[parts[0]] = {"state": parts[1], "pid": pid}
    return out


def status():
    """Process table, or None when Supervisor cannot be queried (unknown, never assumed RUNNING)."""
    try:
        r = supervisorctl("status", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    parsed = parse_status(r.stdout)
    return parsed or None


class Calendar:
    """Session days = weekdays not listed as NSE holidays.

    File data/nse_holidays.json: {"holidays": ["YYYY-MM-DD", ...], "valid_through": "YYYY-MM-DD", "source": "..."}
    Every holiday must be a real ISO date, valid_through must be a date, source a non-empty string. The file is
    re-read whenever its mtime changes (an owner update applies on the next controller tick, after validation).
    problem(d): None when the file is valid and covers d; else "missing" / "invalid: ..." / "not_covered". With a
    problem the weekday fallback is used and the controller alerts once per day: an unattended-use blocker."""
    def __init__(self, path=None, holidays=None):
        self.path = Path(path or (DATA / "nse_holidays.json"))
        self._mtime, self.error, self.valid_through = None, None, None
        self.holidays = set()
        if holidays is not None:                                 # tests / explicit list: covers everything
            self.holidays, self.valid_through = set(holidays), date.max
            self._fixed = True
            return
        self._fixed = False
        self.refresh()

    def refresh(self):
        if self._fixed:
            return
        try:
            m = self.path.stat().st_mtime
        except OSError:
            self._mtime, self.holidays, self.valid_through, self.error = None, set(), None, "missing"
            return
        if m == self._mtime:
            return
        self._mtime = m
        try:
            doc = json.loads(self.path.read_text())
        except (OSError, ValueError) as e:
            self.holidays, self.valid_through, self.error = set(), None, "invalid: %s" % type(e).__name__
            return
        hol = doc.get("holidays") if isinstance(doc, dict) else None
        vt = doc.get("valid_through") if isinstance(doc, dict) else None
        src = doc.get("source") if isinstance(doc, dict) else None
        if not (isinstance(hol, list) and all(_is_date(h) for h in hol) and _is_date(vt)
                and isinstance(src, str) and src.strip()):
            self.holidays, self.valid_through, self.error = set(), None, "invalid: schema"
            return
        self.holidays, self.valid_through, self.error = set(hol), date.fromisoformat(vt), None

    @property
    def missing(self):
        return self.error is not None

    def problem(self, d):
        if self.error:
            return self.error
        return None if d <= self.valid_through else "not_covered"

    def is_session_day(self, d):
        return d.weekday() < 5 and d.isoformat() not in self.holidays


def ist_now():
    return datetime.now(IST)
