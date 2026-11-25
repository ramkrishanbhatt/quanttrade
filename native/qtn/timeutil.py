"""Exchange-session clock helpers (NSE cash, Asia/Kolkata).

Bars are aligned to the session open (09:15 IST), not to wall-clock multiples from midnight: a 5m bar covers
[09:15, 09:20), [09:20, 09:25) ...; a 15m bar covers [09:15, 09:30), [09:30, 09:45) ... A bar is COMPLETE only
after its end time has passed. Holidays/special sessions come from the Upstox holiday API when authenticated;
otherwise weekends only are known and the state says so.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)
PRE_OPEN = time(9, 0)


def now_ist() -> datetime:
    return datetime.now(IST)


def to_ist(t: datetime) -> datetime:
    if t.tzinfo is None:
        raise ValueError("naive datetime: timezone required")
    return t.astimezone(IST)


def parse_ts(value) -> datetime:
    """ISO-8601 string (with offset) or epoch milliseconds -> aware IST datetime."""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000.0, tz=UTC).astimezone(IST)
    t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return to_ist(t)


def session_bounds(day: date) -> tuple[datetime, datetime]:
    return (datetime.combine(day, SESSION_OPEN, IST), datetime.combine(day, SESSION_CLOSE, IST))


def bar_start(t: datetime, minutes: int) -> datetime:
    """Start of the session-aligned bar containing instant t (t inside the session)."""
    t = to_ist(t)
    open_, _ = session_bounds(t.date())
    if t < open_:
        return open_
    k = int((t - open_).total_seconds() // (minutes * 60))
    return open_ + timedelta(minutes=k * minutes)


def bar_end(start: datetime, minutes: int) -> datetime:
    _, close = session_bounds(start.date())
    return min(start + timedelta(minutes=minutes), close)


def last_completed_bucket_end(t: datetime, minutes: int = 5):
    """End of the most recent COMPLETED session-aligned bar at instant t, or None before the first completes."""
    t = to_ist(t)
    open_, close = session_bounds(t.date())
    if t < open_ + timedelta(minutes=minutes):
        return None
    if t >= close:
        return close
    return bar_start(t, minutes)


def is_weekday(d: date) -> bool:
    return d.weekday() < 5


def iso(t: datetime) -> str:
    return to_ist(t).astimezone(UTC).isoformat(timespec="seconds")
