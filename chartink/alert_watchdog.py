"""ALERT-WATCHDOG-V1: alert-tab failure alarm with one bounded recovery attempt per incident (OFF by default).

Spec: Astra ROUND2_CROSSCHECK section 4 (18 Nov 2026); owner go-ahead 19 Nov; revised for Astra's review of bf85771
(W1 dedicated tab only, W2 validated content only, lifecycle). Enabled only with QUANTTRADE_ALERT_WATCHDOG=1.
N=2 consecutive SOURCE failures (a PROVISIONAL setting, not an empirically established threshold;
QUANTTRADE_ALERT_WATCHDOG_N) raise an alarm and request exactly one recovery attempt for that incident.

Source failure: the alerts page was not read, or was read but its content is not from the current IST session (stale
or empty feed -> STALE_SESSION). Candidate-build errors are internal, never source failures. An empty feed has no
watermark; none is invented.

Recovery (recover()), W1: the only navigable target is a POSITIVELY IDENTIFIED dedicated alerts tab - scheme https,
hostname exactly chartink.com / www.chartink.com, path /alert_triggers or below. The destination URL is validated the
same way. Exactly one such tab -> reload it to the alerts URL (bounded timeout). Several -> AMBIGUOUS_TAB. None ->
NO_DEDICATED_TAB (dashboards, screeners, research, broker and other tabs are never navigated), unless the separately
approved QUANTTRADE_ALERT_WATCHDOG_OPEN_TAB=1 allows opening ONE new tab in the context holding the exact-host Chartink
dashboard. A login landing is LOGIN_REQUIRED (no credentials ever entered); any other landing is LANDED_ELSEWHERE.
At most once: the attempt is claimed and persisted BEFORE navigation; if that cannot be persisted nothing is navigated,
and a process killed mid-attempt leaves the claim, so no later process navigates again (reported INTERRUPTED).

Closing, W2: navigation never clears the alarm. Only a later read that is source-ok AND content-validated (current
IST session, continuity, newest trigger read from the page) with a timezone-aware watermark on the cycle's IST session
day, not older than the last good same-session watermark, closes the incident (RECOVERED). Missing, unparseable, naive,
other-session or contradictory evidence keeps the alarm (UNVERIFIED_CONTENT); an older one is STALE_CONTENT.

State: a small JSON file (each capture cycle is its own process). A missing file starts fresh; an unreadable or
malformed one is STATE_INVALID - alarmed, never authorises navigation, and is left untouched for diagnosis. A failed
save never raises into capture and never authorises navigation. Every observation and attempt is appended to a JSONL
log (host/path only - query strings stripped). The watchdog never writes rows.

Visibility: each decision is printed to stderr by the collector and logged; the dashboard snapshot's capture_metadata
carries status() as of the START of that cycle (i.e. the previous cycle's decision). That is not a dashboard alarm.
"""
import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

IDENTITY = "ALERT-WATCHDOG-V1"
ALERT_URL = "https://chartink.com/alert_triggers/all?direction=desc&page=1&per_page=50"
NAV_TIMEOUT_MS = 20_000
# Recorded clock-skew policy (Astra review of 4c0c955, R2): a trigger may be at most this many seconds after the read
# finished (or after the observation when no read-end is supplied). Anything later is impossible evidence ->
# UNVERIFIED_CONTENT; it never clears an incident and never becomes the good watermark. Boundary tested exactly.
FUTURE_SKEW_S = 60
CHARTINK_HOSTS = frozenset({"chartink.com", "www.chartink.com"})
IST = ZoneInfo("Asia/Kolkata")


def host_path(url):
    if not url:
        return None
    try:
        u = urlparse(str(url))
    except ValueError:
        return None
    return (u.hostname or "") + (u.path or "")


def _parts(url):
    try:
        u = urlparse(str(url or ""))
        return u.scheme, (u.hostname or "").lower(), u.path or ""
    except ValueError:
        return "", "", ""


def is_alerts_url(url):
    """Positive identification of the dedicated alerts page: https, exact Chartink host, /alert_triggers path."""
    scheme, host, path = _parts(url)
    return scheme == "https" and host in CHARTINK_HOSTS and (path == "/alert_triggers" or path.startswith("/alert_triggers/"))


def is_chartink_dashboard(url):
    scheme, host, path = _parts(url)
    return scheme == "https" and host in CHARTINK_HOSTS and path.startswith("/dashboard/")


def category(error):
    e = str(error or "")
    if "candidate build failed" in e:
        return "CANDIDATE_BUILD"
    if "not captured this cycle" in e:
        return "NO_RECOGNISED_TAB"
    if "current IST session" in e or "stale session" in e:
        return "STALE_SESSION"
    if "Timeout" in e or "timeout" in e:
        return "TIMEOUT"
    if "alert snapshot raised" in e:
        return "SNAPSHOT_RAISED"
    if "failed" in e:
        return "READ_WARNING"
    return "UNKNOWN_FAILURE" if e else None


def aware(value):
    """Timezone-aware datetime from an ISO string, else None (never raises)."""
    if isinstance(value, datetime):
        t = value
    elif isinstance(value, str):
        try:
            t = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return t if t.tzinfo is not None and t.utcoffset() is not None else None


def _opt_str(v):
    return v is None or isinstance(v, str)


def state_problem(st):
    """None if `st` matches the schema every consumer relies on, else a short reason (R1: nested fields validated)."""
    if not isinstance(st, dict):
        return "state is not an object"
    cf = st.get("consecutive_failures", 0)
    if type(cf) is not int or cf < 0:
        return "consecutive_failures is not a non-negative integer"
    inc = st.get("incident")
    if inc is not None:
        if not isinstance(inc, dict):
            return "incident is not an object"
        if not isinstance(inc.get("id"), str) or not inc["id"]:
            return "incident.id missing or not a string"
        if aware(inc.get("opened_utc")) is None:
            return "incident.opened_utc missing or not a timezone-aware time"
        for k in ("alarm", "recovery_requested"):
            if type(inc.get(k)) is not bool:
                return "incident.%s missing or not a boolean" % k
        if not _opt_str(inc.get("recovery_result")) or not _opt_str(inc.get("recovery_claimed_utc")):
            return "incident recovery fields have the wrong type"
        if not isinstance(inc.get("categories"), list) or not all(_opt_str(c) for c in inc["categories"]):
            return "incident.categories is not a list of strings"
    lg = st.get("last_good")
    if lg is not None:
        if not isinstance(lg, dict):
            return "last_good is not an object"
        if aware(lg.get("cycle_utc")) is None or aware(lg.get("watermark")) is None:
            return "last_good.cycle_utc/watermark missing or not timezone-aware"
    return None


def valid_watermark(value, session_day):
    """A timezone-aware ISO timestamp on the given IST session day, else None (never raises)."""
    t = aware(value) if isinstance(value, str) else None
    if t is None:
        return None
    return t if t.astimezone(IST).date().isoformat() == session_day else None


class AlertWatchdog:
    def __init__(self, enabled=False, state_path=None, log_path=None, n_failures=2, open_tab=False):
        self.enabled = bool(enabled)
        self.state_path = Path(state_path) if state_path else None
        self.log_path = Path(log_path) if log_path else None
        self.n_failures = int(n_failures)
        self.open_tab = bool(open_tab)
        self.state = self._load() if self.enabled else {}

    # ---------- persistence ----------
    @staticmethod
    def _fresh():
        return {"consecutive_failures": 0, "incident": None, "last_good": None}

    def _load(self):
        try:
            raw = self.state_path.read_bytes()
        except FileNotFoundError:
            return self._fresh()
        except (OSError, AttributeError) as e:
            return dict(self._fresh(), state_invalid="unreadable: %s" % type(e).__name__)
        try:
            st = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return dict(self._fresh(), state_invalid="malformed JSON or encoding")
        problem = state_problem(st)
        if problem:
            return dict(self._fresh(), state_invalid=problem)
        st.setdefault("consecutive_failures", 0)
        st.setdefault("incident", None)
        st.setdefault("last_good", None)
        return st

    def _save(self):
        """Atomic write; False on any failure (never raises into capture)."""
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(str(self.state_path) + ".tmp")
            tmp.write_text(json.dumps(self.state, indent=1, default=str))
            os.replace(tmp, self.state_path)
            return True
        except Exception:
            return False

    def _log(self, rec):
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a") as f:
                f.write(json.dumps(dict(rec, identity=IDENTITY), default=str) + "\n")
        except Exception:
            pass

    def status(self):
        """Compact status for the dashboard snapshot metadata (None when disabled). Never raises: it is evaluated
        before capture, so any failure is reported as an alarmed status instead of aborting collection (R1)."""
        if not self.enabled:
            return None
        try:
            return self._status()
        except Exception as e:
            return {"identity": IDENTITY, "alarm": True, "status_error": type(e).__name__, "incident_id": None,
                    "consecutive_failures": None, "recovery_result": None}

    def _status(self):
        if self.state.get("state_invalid"):
            return {"identity": IDENTITY, "alarm": True, "state_invalid": self.state["state_invalid"], "incident_id": None,
                    "consecutive_failures": None, "recovery_result": None}
        inc = self.state.get("incident")
        result = inc and inc.get("recovery_result")
        if inc and inc.get("recovery_claimed_utc") and not result:
            result = "INTERRUPTED"
        return {"identity": IDENTITY, "alarm": bool(inc and inc.get("alarm")), "incident_id": inc and inc["id"],
                "consecutive_failures": self.state.get("consecutive_failures", 0), "recovery_result": result}

    # ---------- per cycle ----------
    def observe(self, summary, now):
        """Record one capture cycle's alert-source outcome. Returns {action, ...} or None when disabled.
        action: NONE | RECOVER (once per incident) | ALARM_ONLY | RECOVERED | STALE_CONTENT | UNVERIFIED_CONTENT |
        STATE_INVALID."""
        if not self.enabled:
            return None
        now_s = now.isoformat()
        session_day = now.astimezone(IST).date().isoformat()
        source_ok = summary.get("alert_source_ok") is True
        cat = None if source_ok else category(summary.get("alert_read_error"))
        base = {"cycle_utc": now_s, "session_day": session_day, "alert_tabs": summary.get("alert_tabs"), "category": cat,
                "alert_url_seen": host_path(summary.get("alert_url_seen") or summary.get("alert_url")),
                "read_started_utc": summary.get("alert_read_started_utc"), "read_ended_utc": summary.get("alert_read_ended_utc"),
                "newest_trigger": summary.get("newest_trigger"),
                "content_validated": summary.get("alert_content_validated") is True}
        st = self.state
        if st.get("state_invalid"):
            out = dict(base, action="STATE_INVALID", alarm=True, state_invalid=st["state_invalid"],
                       note="watchdog state unreadable; left untouched; no recovery is authorised until it is repaired")
            self._log(out)
            return out
        inc = st.get("incident")
        if source_ok:
            claimed_day = summary.get("alert_session_day")
            wm = valid_watermark(summary.get("newest_trigger"), session_day)
            reason = None
            if summary.get("alert_content_validated") is not True:
                reason = "content not validated (session/continuity/page watermark)"
            elif wm is None:
                reason = "watermark missing, naive, unparseable or not on the IST session day"
            elif claimed_day is not None and claimed_day != session_day:
                reason = "claimed session day contradicts the cycle's IST session day"
            else:
                reason = self._timing_problem(summary, wm, now)
            validated = reason is None
            if not validated:
                if inc:
                    out = dict(base, action="UNVERIFIED_CONTENT", incident_id=inc["id"], alarm=inc.get("alarm", False),
                               consecutive_failures=st["consecutive_failures"], unverified_reason=reason,
                               note="read succeeded but current-session content/continuity/watermark not validated; "
                                    "incident stays open")
                    persisted = self._save()
                    self._log(dict(out, persisted=persisted))
                    return out
                st["consecutive_failures"] = 0                      # the source is reachable; last_good is NOT updated
                out = dict(base, action="NONE", consecutive_failures=0, alarm=False, unverified_reason=reason,
                           note="read ok but content not validated; not used as a watermark; continuity not proven")
                persisted = self._save()
                self._log(dict(out, persisted=persisted))
                return out
            last = st.get("last_good") or {}
            before = valid_watermark(last.get("watermark"), session_day)      # same-session ordering only
            if inc and before is not None and wm < before:
                out = dict(base, action="STALE_CONTENT", incident_id=inc["id"], alarm=True,
                           consecutive_failures=st["consecutive_failures"],
                           note="content read but its newest trigger is older than the last good watermark")
                persisted = self._save()
                self._log(dict(out, persisted=persisted))
                return out
            if inc:
                out = dict(base, action="RECOVERED", outcome="RECOVERED", incident_id=inc["id"], alarm=False,
                           consecutive_failures=0, recovery_result=self.status()["recovery_result"],
                           last_good_watermark_before=last.get("watermark"),
                           unread_interval=[last.get("cycle_utc") or inc["opened_utc"], now_s],
                           continuity_note="alerts first seen after recovery keep their actual first-captured time; "
                                           "nothing is backdated; source delays inside the unread interval are untestable")
            else:
                out = dict(base, action="NONE", consecutive_failures=0, alarm=False)
            st.update(incident=None, consecutive_failures=0, last_good={"cycle_utc": now_s, "watermark": wm.isoformat()})
            persisted = self._save()
            self._log(dict(out, persisted=persisted))
            return out
        st["consecutive_failures"] = st.get("consecutive_failures", 0) + 1
        if inc is None:
            inc = st["incident"] = {"id": uuid.uuid4().hex[:12], "opened_utc": now_s, "alarm": False,
                                    "recovery_requested": False, "recovery_result": None, "categories": []}
        inc["categories"].append(cat)
        action = "NONE"
        if st["consecutive_failures"] >= self.n_failures:
            inc["alarm"] = True
            if not inc["recovery_requested"]:
                inc["recovery_requested"] = True
                action = "RECOVER"
            else:
                action = "ALARM_ONLY"
        persisted = self._save()
        out = dict(base, action=action, incident_id=inc["id"], alarm=inc["alarm"],
                   consecutive_failures=st["consecutive_failures"], recovery_result=self.status()["recovery_result"])
        if not persisted:
            out["persist_failed"] = True
            if action == "RECOVER":                                   # an unpersisted request authorises nothing
                inc["recovery_requested"] = False
                out["action"] = "ALARM_ONLY"
        self._log(out)
        return out

    @staticmethod
    def _timing_problem(summary, wm, now):
        """R2: the trigger may not postdate the read (FUTURE_SKEW_S tolerance); supplied read times must be
        timezone-aware and ordered start <= end <= observation. Returns a reason or None."""
        start_raw, end_raw = summary.get("alert_read_started_utc"), summary.get("alert_read_ended_utc")
        start, end = aware(start_raw), aware(end_raw)
        if (start_raw is not None and start is None) or (end_raw is not None and end is None):
            return "read start/end time unparseable or naive"
        if start is not None and end is not None and start > end:
            return "read start is after read end"
        if end is not None and end > now:
            return "read end is after the observation time"
        ref = end or now
        if (wm - ref).total_seconds() > FUTURE_SKEW_S:
            return "trigger %s is in the future of the read (%s) beyond %ss" % (wm.isoformat(), ref.isoformat(), FUTURE_SKEW_S)
        return None

    # ---------- the single bounded attempt ----------
    def recover(self, browser, decision, alert_url=ALERT_URL):
        """Perform the one recovery attempt requested by observe(); only a positively identified alerts tab."""
        inc = self.state.get("incident") if self.enabled and not self.state.get("state_invalid") else None
        if not inc or not decision or decision.get("action") != "RECOVER" or decision.get("incident_id") != inc["id"] \
                or not inc.get("recovery_requested") or inc.get("recovery_result") or inc.get("recovery_claimed_utc"):
            return {"result": "NOT_REQUESTED"}
        if not is_alerts_url(alert_url):
            return self._finish(inc, "INVALID_DESTINATION", None, 0)
        candidates, dash_ctx = [], None
        for ctx in browser.contexts:
            for page in ctx.pages:
                url = getattr(page, "url", "")
                if is_alerts_url(url):
                    candidates.append(page)
                elif dash_ctx is None and is_chartink_dashboard(url):
                    dash_ctx = ctx
        if len(candidates) > 1:
            return self._finish(inc, "AMBIGUOUS_TAB", None, len(candidates))
        if not candidates and not (self.open_tab and dash_ctx is not None):
            return self._finish(inc, "NO_DEDICATED_TAB", None, 0)
        # at-most-once: persist the claim before touching any tab
        inc["recovery_claimed_utc"] = datetime.now(IST).isoformat()
        if not self._save():
            inc.pop("recovery_claimed_utc", None)
            self._log({"action": "RECOVERY_ATTEMPT", "incident_id": inc["id"], "recovery_result": "NOT_ATTEMPTED_PERSIST_FAILED",
                       "alarm": True})
            return {"result": "NOT_ATTEMPTED_PERSIST_FAILED", "incident_id": inc["id"]}
        result, landed = None, None
        try:
            if candidates:
                target, result = candidates[0], "NAVIGATED"
            else:
                target, result = dash_ctx.new_page(), "OPENED_DEDICATED_TAB"
            target.goto(alert_url, timeout=NAV_TIMEOUT_MS, wait_until="domcontentloaded")
            landed_url = getattr(target, "url", "")
            landed = host_path(landed_url)
            if landed and "login" in landed.lower():
                result = "LOGIN_REQUIRED"
            elif not is_alerts_url(landed_url):
                result = "LANDED_ELSEWHERE"
        except Exception as e:  # bounded single attempt; failure stays visible
            result = "RECOVERY_FAILED"
            landed = "error: %s" % type(e).__name__
        return self._finish(inc, result, landed, len(candidates))

    def _finish(self, inc, result, landed, n):
        inc["recovery_result"] = result
        self._log({"cycle_utc": None, "action": "RECOVERY_ATTEMPT", "incident_id": inc["id"], "recovery_result": result,
                   "target_host_path": landed, "candidates": n, "alarm": True,
                   "note": "navigation alone does not clear the alarm; a later validated content read must"})
        self._save()
        return {"result": result, "incident_id": inc["id"]}


def from_env(env=None, root=None):
    env = os.environ if env is None else env
    root = Path(root or Path(__file__).resolve().parent)
    return AlertWatchdog(enabled=env.get("QUANTTRADE_ALERT_WATCHDOG") == "1",
                         state_path=root / "alert_watchdog" / "state.json", log_path=root / "alert_watchdog" / "log.jsonl",
                         n_failures=int(env.get("QUANTTRADE_ALERT_WATCHDOG_N", "2")),
                         open_tab=env.get("QUANTTRADE_ALERT_WATCHDOG_OPEN_TAB") == "1")
