"""Download-file validation for the MAST exit study (amendment 1, M4). Research only."""
import gzip
import hashlib
import json


def validate_saved(entry, path, want_first, want_last, edge_days=7):
    """True only if the file exists, its SHA-256, row count, first/last dates match the manifest entry, every row is
    a well-formed candle, and it covers the requested range (first session within edge_days of want_first, last
    session within edge_days of want_last).  Manifest status alone is never trusted."""
    from datetime import date
    if not entry or entry.get("status") != "OK":
        return False, "status_not_ok"
    if not path.exists():
        return False, "missing_file"
    blob = path.read_bytes()
    if hashlib.sha256(blob).hexdigest() != entry.get("sha256"):
        return False, "sha_mismatch"
    try:
        rows = json.loads(gzip.decompress(blob))
    except Exception:
        return False, "unreadable"
    ok, why = validate_rows(rows)
    if not ok:
        return False, "bad_structure:" + why
    if not rows or len(rows) != entry.get("rows") or rows[0][0][:10] != entry.get("first") \
            or rows[-1][0][:10] != entry.get("last"):
        return False, "manifest_mismatch"
    d = lambda s: date.fromisoformat(s[:10])
    if (d(rows[0][0]) - d(want_first)).days > edge_days or (d(want_last) - d(rows[-1][0])).days > edge_days \
            or d(rows[0][0]) < d(want_first) or d(rows[-1][0]) > d(want_last):
        return False, "coverage_short"
    return True, "OK"


def coverage_status(rows, want_first, want_last, edge_days=7):
    """OK when the requested range is covered; otherwise PARTIAL_UNVERIFIED (e.g. later listing) -- never assumed."""
    from datetime import date
    d = lambda s: date.fromisoformat(s[:10])
    full = (d(rows[0][0]) - d(want_first)).days <= edge_days and (d(want_last) - d(rows[-1][0])).days <= edge_days
    return "OK" if full else "PARTIAL_UNVERIFIED"


def validate_rows(rows):
    """Sorted, unique dates; finite, positive prices; low <= min(open, close) <= max(open, close) <= high."""
    import math
    prev = None
    for r in rows:
        if not (isinstance(r, list) and len(r) >= 5 and isinstance(r[0], str) and len(r[0]) >= 10):
            return False, "shape"
        if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in r[1:5]):
            return False, "non_finite_or_non_positive:%s" % r[0][:10]
        o, h, l, c = r[1:5]
        if not (l <= min(o, c) and max(o, c) <= h):
            return False, "ohlc:%s" % r[0][:10]
        d = r[0][:10]
        if prev is not None and d <= prev:
            return False, ("duplicate:%s" if d == prev else "unsorted:%s") % d
        prev = d
    return True, "OK"


def consensus_calendar(dates_by_symbol, min_share=0.5, ambiguous_floor=0.05):
    """Trading sessions = dates on which >= min_share of the symbols already listed by that date have a bar.
    Returns (calendar, ambiguous_dates). UNVERIFIED against the exchange calendar; ambiguous dates are reported."""
    from collections import Counter
    firsts = [min(ds) for ds in dates_by_symbol.values() if ds]
    cnt = Counter(d for ds in dates_by_symbol.values() for d in set(ds))
    cal, amb = [], []
    for d in sorted(cnt):
        active = sum(1 for f in firsts if f <= d)          # listed by d (an early data end is not a delisting)
        share = cnt[d] / active if active else 0
        if share >= min_share:
            cal.append(d)
        elif share >= ambiguous_floor:
            amb.append(d)
    return cal, amb


def _evidence_class(d, evidence):
    for e in evidence or []:
        if e.get("from") <= d <= e.get("to") and (e.get("source") or "").strip():
            return "VERIFIED_" + e.get("kind", "SUSPENSION").upper()
    return None


def session_coverage(dates, calendar, want_first, want_last, evidence=None):
    """Compare a symbol's bar dates with the calendar INSIDE [want_first, want_last].
    Missing sessions are MISSING_UNVERIFIED unless evidence with a non-empty source covers them.
    Sessions before the first bar are LATER_LISTING_UNVERIFIED (never assumed verified)."""
    have = set(dates)
    span = [d for d in calendar if want_first <= d <= want_last]
    first = min(dates) if dates else None
    before = [d for d in span if first is None or d < first]
    inside = [d for d in span if first is not None and d >= first and d not in have]
    classes = {d: (_evidence_class(d, evidence) or "MISSING_UNVERIFIED") for d in inside}
    unverified = [d for d, c in classes.items() if c == "MISSING_UNVERIFIED"]
    if not dates:
        status = "NO_DATA_UNVERIFIED"
    elif unverified:
        status = "INCOMPLETE"
    elif inside:
        status = "COMPLETE_WITH_VERIFIED_GAPS"
    elif before:
        status = "COMPLETE_FROM_FIRST_BAR"
    else:
        status = "COMPLETE"
    return {"status": status, "first": first, "last": max(dates) if dates else None, "sessions_expected": len(span),
            "before_first": len(before), "before_first_class": "LATER_LISTING_UNVERIFIED" if before else None,
            "missing_internal": inside, "missing_class": classes}


def trade_coverage(dates, calendar, entry_date, end_date, warmup=15, evidence=None):
    """A trade needs EVERY calendar session from `warmup` sessions before entry through end_date (decision and fill
    bars, ATR warm-up). Any absent bar -> INSUFFICIENT with the dates and their class (a verified suspension still
    leaves no decision/fill bar, so it is reported but remains INSUFFICIENT)."""
    if entry_date not in calendar:
        return "INSUFFICIENT", "entry_not_a_session:%s" % entry_date
    i = calendar.index(entry_date)
    if i < warmup:
        return "INSUFFICIENT", "calendar_history_short:%d<%d" % (i, warmup)
    need = [d for d in calendar[i - warmup:] if d <= end_date]
    have = set(dates)
    miss = [d for d in need if d not in have]
    if miss:
        return "INSUFFICIENT", ";".join("%s:%s" % (d, _evidence_class(d, evidence) or "MISSING_UNVERIFIED") for d in miss)
    return "OK", ""
