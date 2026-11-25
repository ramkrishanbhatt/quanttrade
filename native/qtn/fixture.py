"""Deterministic FIXTURE market (clearly labelled; never LIVE). Used by tests, demo mode and EOD replay checks.

Generates, from a seed: a small universe, 320 daily candles per instrument, 4 prior intraday sessions of 1m candles,
and a simulated current session streamed as quotes every `tick_s` seconds. A few instruments carry scripted
patterns (volume breakout trend, early momentum, breakdown with volume) so every pipeline stage is exercised.
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from .timeutil import IST, session_bounds

FIXTURE_SYMBOLS = ["FXBULL", "FXMOMO", "FXBEAR", "FXFLAT", "FXCHOP", "FXGAP"]


def fixture_members():
    return [{"symbol": s, "index_symbol": s, "isin": "INFIXTURE%03d" % i, "instrument_key": "NSE_EQ|FIX%03d" % i,
             "industry": "Fixture", "company": s + " Fixture Ltd", "tick_size": 0.05, "lot_size": 1,
             "instrument_type": "EQ"} for i, s in enumerate(FIXTURE_SYMBOLS)]


def _prev_weekdays(d: date, n: int):
    out = []
    x = d
    while len(out) < n:
        x -= timedelta(days=1)
        if x.weekday() < 5:
            out.append(x)
    return list(reversed(out))


def daily_history(symbol: str, session: date, seed: int = 7):
    rnd = random.Random("%s-%d-daily" % (symbol, seed))
    px = 100 + rnd.random() * 900
    drift = {"FXBULL": 0.0015, "FXBEAR": -0.0015, "FXMOMO": 0.001}.get(symbol, 0.0)
    rows = []
    for d in _prev_weekdays(session, 320):
        o = px
        c = o * (1 + drift + rnd.gauss(0, 0.012))
        h = max(o, c) * (1 + abs(rnd.gauss(0, 0.006)))
        l = min(o, c) * (1 - abs(rnd.gauss(0, 0.006)))
        rows.append({"date": d, "open": round(o, 2), "high": round(h, 2), "low": round(l, 2), "close": round(c, 2),
                     "volume": int(200000 + rnd.random() * 300000)})
        px = c
    return rows


def _path(symbol, day, start_px, rnd, scripted):
    """Per-minute (close, volume) for one session; scripted patterns only when scripted=True."""
    out = []
    px = start_px
    for m in range(375):
        mu, sd, vol = 0.0, 0.0012, 600 + rnd.random() * 500
        if scripted:
            if symbol == "FXBULL" and 10 <= m < 120:
                mu, vol = 0.0009, vol * (1.4 if m % 5 else 4.5)
            if symbol == "FXMOMO" and 3 <= m < 60:
                mu, vol = 0.0011, vol * 3.0
            if symbol == "FXBEAR" and 30 <= m < 200:
                mu, vol = -0.0010, vol * (1.3 if m % 5 else 4.0)
            if symbol == "FXGAP" and m == 0:
                px *= 1.03
        px = px * (1 + mu + rnd.gauss(0, sd))
        out.append((round(px, 2), int(vol)))
    return out


def intraday_history(symbol, session: date, daily, seed=7):
    """REST-style candles [iso, o, h, l, c, v, oi] newest first, for 4 prior sessions."""
    rows = []
    days = _prev_weekdays(session, 4)
    by_date = {r["date"]: r for r in daily}
    for d in days:
        rnd = random.Random("%s-%s-%d-intra" % (symbol, d, seed))
        base = by_date.get(d, daily[-1])["open"]
        open_, _ = session_bounds(d)
        prev = base
        for m, (c, v) in enumerate(_path(symbol, d, base, rnd, False)):
            t = open_ + timedelta(minutes=m)
            o = prev
            h = max(o, c) * (1 + abs(rnd.gauss(0, 0.0004)))
            l = min(o, c) * (1 - abs(rnd.gauss(0, 0.0004)))
            rows.append([t.isoformat(), round(o, 2), round(h, 2), round(l, 2), c, v, 0])
            prev = c
    return list(reversed(rows))


class FixtureSession:
    """Streams quotes for the current session. Quote times are simulated; source='fixture'."""

    def __init__(self, members, session: date, daily_by_key, seed=7, tick_s=10):
        self.members = members
        self.session = session
        self.tick_s = tick_s
        self.paths = {}
        for m in members:
            d = daily_by_key[m["instrument_key"]]
            rnd = random.Random("%s-%s-%d-today" % (m["symbol"], session, seed))
            self.paths[m["instrument_key"]] = (d[-1]["close"], _path(m["symbol"], session, d[-1]["close"], rnd, True),
                                               random.Random("%s-ticks" % m["symbol"]))
        self.state = {k: {"vtt": 0, "pv": 0.0, "o": None, "h": None, "l": None} for k in self.paths}

    def quotes_at(self, t: datetime):
        open_, close = session_bounds(self.session)
        if t < open_ or t >= close:
            return []
        m = int((t - open_).total_seconds() // 60)
        frac = ((t - open_).total_seconds() % 60) / 60.0
        out = []
        for key, (cp, path, rnd) in self.paths.items():
            prev_c = path[m - 1][0] if m > 0 else cp
            c, v = path[m]
            ltp = round(prev_c + (c - prev_c) * min(1.0, frac + 1.0 / 6), 2)
            st = self.state[key]
            dv = int(v * self.tick_s / 60.0)
            st["vtt"] += dv
            st["pv"] += ltp * dv
            st["o"] = st["o"] if st["o"] is not None else ltp
            st["h"] = max(st["h"] or ltp, ltp)
            st["l"] = min(st["l"] or ltp, ltp)
            out.append({"key": key, "ltp": ltp, "cp": cp, "ltt": t, "recv": t, "vtt": st["vtt"],
                        "atp": round(st["pv"] / st["vtt"], 4) if st["vtt"] else None,
                        "day_open": st["o"], "day_high": st["h"], "day_low": st["l"], "i1": [], "source": "fixture"})
        return out


def run_fixture_day(desk, session: date, until: datetime = None, tick_s=10, seed=7):
    """Drive a Desk through a simulated session (as fast as possible). Returns the desk."""
    daily_by_key = {}
    for m in desk.members:
        d = daily_history(m["symbol"], session, seed)
        daily_by_key[m["instrument_key"]] = d
        desk.set_daily(m["instrument_key"], d)
        desk.ingest_backfill(m["instrument_key"], intraday_history(m["symbol"], session, d, seed))
    fs = FixtureSession(desk.members, session, daily_by_key, seed, tick_s)
    open_, close = session_bounds(session)
    end = until or close + timedelta(seconds=10)
    t = open_
    desk.feed_state = "FIXTURE"
    now = {"t": t}
    desk.clock = lambda: now["t"]
    while t <= end:
        now["t"] = t
        for q in fs.quotes_at(t):
            desk.on_quote(q)
        desk.step(t)
        t += timedelta(seconds=tick_s)
    return desk
