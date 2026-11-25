"""Read-only candles for the card chart (display only, 2026-11-03).

Sources, all already on disk: recorded 1m bars (candles_1m) for 1m/5m/15m/1h, the newest daily cache for 1D,
the MAST weekly cache for 1W. Today's recorded minutes extend the last daily/weekly bar. No network, no writes.
Times are IST wall-clock seconds encoded as UTC, so a UTC chart axis reads IST.

2026-11-04 corrections (Astra review): bounded parsed-file cache; a cached day/week that was still forming when the cache
was written is reconciled with newer recorded data (open kept, high/low widened, newer close, max volume so nothing is
double counted); a period whose close had passed when the cache was written is official and never overwritten;
intraday reads are limited to a recent window instead of the symbol's whole history."""
import gzip
import json
import sqlite3
import math
import threading
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TF_MIN = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}
TFS = list(TF_MIN) + ["1d", "1w"]
MEMO_MAX = 2            # parsed whole-file caches kept: the newest daily cache and the weekly cache
_memo, _lock = OrderedDict(), threading.Lock()
CLOSE_S = 15 * 3600 + 30 * 60   # NSE cash session close, IST
IST = timezone(timedelta(hours=5, minutes=30))


def _cached(path):
    """Parse a gz JSON once per file version (the daily cache is several MB)."""
    p = Path(path)
    k = (str(p), p.stat().st_mtime)
    with _lock:
        if k not in _memo:
            for old in [x for x in _memo if x[0] == k[0]]:
                del _memo[old]
            with gzip.open(p, "rt") as f:
                _memo[k] = json.load(f)
            while len(_memo) > MEMO_MAX:
                _memo.popitem(last=False)
        _memo.move_to_end(k)
        return _memo[k]


def _observed(path):
    """When a cache file was written, as IST wall-clock seconds (same encoding as bar times)."""
    return _wall(datetime.fromtimestamp(Path(path).stat().st_mtime, timezone.utc).isoformat())


def _reconcile(old, new):
    """Merge a forming cached bar with a newer view of the same period."""
    return {"t": old["t"], "o": old["o"], "h": max(old["h"], new["h"]), "l": min(old["l"], new["l"]), "c": new["c"],
            "v": max(old["v"] or 0, new["v"] or 0)}


def _merge(bars, newer, forming):
    """Extend bars with newer ones; if the last stored bar was forming, reconcile it with the same-period newer bar."""
    if forming and bars and newer and newer[0]["t"] == bars[-1]["t"]:
        bars = bars[:-1] + [_reconcile(bars[-1], newer[0])]
        newer = newer[1:]
    return _extend(bars, newer)


def _wall(dt_str):
    d = datetime.fromisoformat(dt_str)
    if d.tzinfo is not None:
        d = d.astimezone(IST).replace(tzinfo=None)
    return int(d.replace(tzinfo=timezone.utc).timestamp())


def _day(d):
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


def minutes(db_path, key, since=None, days=None):
    """Recorded 1m bars for key; since = first date, or days = calendar days back from the newest stored minute."""
    c = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        c.execute("PRAGMA query_only=ON")
        if days and not since:
            last = c.execute("SELECT max(start_ist) FROM candles_1m WHERE instrument_key=?", (key,)).fetchone()[0]
            if last:
                since = (date.fromisoformat(last[:10]) - timedelta(days=days)).isoformat()
        q = "SELECT start_ist,o,h,l,c,v FROM candles_1m WHERE instrument_key=?" + (" AND start_ist>=?" if since else "") + " ORDER BY start_ist"
        return [{"t": _wall(r[0]), "o": r[1], "h": r[2], "l": r[3], "c": r[4], "v": r[5] or 0}
                for r in c.execute(q, (key, since) if since else (key,))]
    finally:
        c.close()


def bucket(rows, size_s, origin_s=0):
    """Group ascending bars into buckets of size_s seconds counted from origin_s within each day."""
    out = []
    for r in rows:
        day = r["t"] - r["t"] % 86400
        b = day + origin_s + ((r["t"] - day - origin_s) // size_s) * size_s
        if out and out[-1]["t"] == b:
            x = out[-1]
            x["h"], x["l"], x["c"], x["v"] = max(x["h"], r["h"]), min(x["l"], r["l"]), r["c"], x["v"] + r["v"]
        else:
            out.append({"t": b, "o": r["o"], "h": r["h"], "l": r["l"], "c": r["c"], "v": r["v"]})
    return out


def _weeks(days):
    out = []
    for r in days:
        d = datetime.fromtimestamp(r["t"], timezone.utc).date()
        w = _day(d - timedelta(days=d.weekday()))
        if out and out[-1]["t"] == w:
            x = out[-1]
            x["h"], x["l"], x["c"], x["v"] = max(x["h"], r["h"]), min(x["l"], r["l"]), r["c"], x["v"] + r["v"]
        else:
            out.append({**r, "t": w})
    return out


def _extend(bars, newer):
    """Append bars strictly after the last stored one (today's recorded session extends the cache)."""
    last = bars[-1]["t"] if bars else -1
    return bars + [b for b in newer if b["t"] > last]


def daily(data_dir, db_path, key):
    files = sorted(Path(data_dir, "cache").glob("daily_*.json.gz"))
    rows = []
    forming = False
    if files and key:
        raw = _cached(files[-1]).get(key) or []
        rows = sorted(({"t": _day(date.fromisoformat(r[0][:10])), "o": r[1], "h": r[2], "l": r[3], "c": r[4], "v": r[5] or 0}
                       for r in raw), key=lambda x: x["t"])
        # The file for date D normally holds completed sessions before D. A row for D or later is only official if the
        # file was written after that session's close; otherwise it was forming and newer minutes may update it.
        if rows:
            fdate = _day(date.fromisoformat(files[-1].name[6:16])) if files[-1].name[6:16].count("-") == 2 else 0
            forming = rows[-1]["t"] >= fdate and _observed(files[-1]) < rows[-1]["t"] + CLOSE_S
    if key:
        last = datetime.fromtimestamp(rows[-1]["t"], timezone.utc).date() if rows else None
        since = (last if forming else last + timedelta(days=1)).isoformat() if last else None
        rows = _merge(rows, bucket(minutes(db_path, key, since), 86400), forming)
    return rows, (files[-1].name if files else None)


def weekly(data_dir, db_path, symbol, key):
    p = Path(data_dir, "mast_weekly", "weekly_bars_latest.json.gz")
    bars, forming = [], False
    if p.exists():
        doc = _cached(p)
        bars = [{"t": _day(date.fromisoformat(b["week_start"])), "o": b["open"], "h": b["high"], "l": b["low"], "c": b["close"],
                 "v": b.get("volume", 0)} for b in doc["bars"].get(symbol, [])]
        # The newest cached week is official only if the cache was observed after that week's Friday close.
        if bars:
            obs = _wall(doc["as_of"]) if doc.get("as_of") else _observed(p)
            forming = obs < bars[-1]["t"] + 4 * 86400 + CLOSE_S
    d, _ = daily(data_dir, db_path, key)
    wk = _weeks(d)
    if bars and wk:
        bars = _merge(bars, [w for w in wk if w["t"] >= bars[-1]["t"]], forming)   # forming week from daily/minute data
    return bars or wk


def candles(cfg, members_by_symbol, symbol, tf):
    symbol = (symbol or "").strip().upper()
    if tf not in TFS:
        raise ValueError("tf must be one of " + ",".join(TFS))
    key = (members_by_symbol.get(symbol) or {}).get("instrument_key")
    if tf in TF_MIN:
        # Enough calendar days for 2,000 bars plus indicator warm-up (375 one-minute bars per session, ~5 sessions/week).
        rows = minutes(cfg.db_path, key, days=math.ceil(2200 * TF_MIN[tf] / 375 * 7 / 5) + 4) if key else []
        bars = bucket(rows, TF_MIN[tf] * 60, 9 * 3600 + 15 * 60) if tf != "1m" else rows
        src = "recorded 1m bars (candles_1m)"
    elif tf == "1d":
        bars, f = daily(cfg.data_dir, cfg.db_path, key)
        src = "daily cache " + (f or "missing") + " + recorded minutes"
    else:
        bars = weekly(cfg.data_dir, cfg.db_path, symbol, key)
        src = "MAST weekly cache + daily/recorded minutes for the newest week"
    return {"symbol": symbol, "tf": tf, "instrument_key": key, "source": src, "bars": bars[-2000:],
            "note": "Display only. Times are IST shown on a UTC axis." if bars else "No stored candles for this symbol/timeframe."}
