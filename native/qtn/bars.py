"""Candle construction: ticks / REST 1m candles -> session-aligned 1m, 5m, 15m bars.

Rules
* A 1m bar [t, t+1m) is built from ticks whose last-trade-time (ltt) falls inside it. Volume is the delta of
  cumulative day volume (vtt). The first bar seen without a prior vtt baseline is flagged volume_partial.
* REST candles (Upstox, exchange-sourced) replace tick-built bars for the same minute: source="rest".
* 5m/15m bars aggregate 1m bars inside session-aligned windows starting 09:15. A higher bar is COMPLETE only when
  as_of >= its end; otherwise it is the FORMING bar and is never used by rules that ask for completed bars.
* Ticks older than the newest accepted ltt are counted as out_of_order and ignored; identical (ltt, vtt, ltp)
  repeats are counted as duplicates.
* COVERAGE (review 2026-10-16): elapsed time is not observed coverage. A minute with no bar is either a no-trade
  minute or a dropped feed. It counts as RESOLVED (no trades) only inside an interval covered by an exchange-candle
  batch (`ingest_candles(..., covered_until)`); otherwise it is UNKNOWN. An aggregate bar is `complete` only when
  it has zero UNKNOWN minutes. Incomplete bars are kept (for display/diagnostics) but flagged.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timedelta

from .timeutil import bar_end, bar_start, parse_ts, session_bounds, to_ist


class Bar:
    __slots__ = ("start", "minutes", "open", "high", "low", "close", "volume", "source", "volume_partial", "n",
                 "missing_unknown", "missing_resolved")

    def __init__(self, start, minutes, o, h, l, c, v, source="ticks", volume_partial=False, n=1,
                 missing_unknown=0, missing_resolved=0):
        self.start, self.minutes = start, minutes
        self.open, self.high, self.low, self.close, self.volume = o, h, l, c, v
        self.source, self.volume_partial, self.n = source, volume_partial, n
        self.missing_unknown, self.missing_resolved = missing_unknown, missing_resolved

    @property
    def complete(self):
        return self.missing_unknown == 0

    @property
    def end(self):
        # NSE session is 375 minutes = 75 x 5m = 25 x 15m, so aligned bars never straddle 15:30
        return self.start + timedelta(minutes=self.minutes)

    def as_dict(self):
        return {"start": self.start.isoformat(), "minutes": self.minutes, "open": self.open, "high": self.high,
                "low": self.low, "close": self.close, "volume": self.volume, "source": self.source,
                "volume_partial": self.volume_partial}


class TickResult(str):
    """String status that is truthy only when the tick was accepted (keeps old boolean call sites honest)."""

    def __bool__(self):
        return self == "accepted"


class _BarDict(dict):
    """dict that invalidates the owner's sorted index / aggregate cache on writes."""

    def __init__(self, owner):
        super().__init__()
        self._owner = owner

    def __setitem__(self, k, v):
        if k not in self:
            self._owner._sorted = None
        self._owner._agg_cache = {kk: vv for kk, vv in self._owner._agg_cache.items() if kk[1] != k.date()} \
            if self._owner._agg_cache and any(kk[1] == k.date() for kk in self._owner._agg_cache) else self._owner._agg_cache
        super().__setitem__(k, v)


class InstrumentBars:
    def __init__(self, key: str):
        self.key = key
        self.m1 = _BarDict(self)  # start -> Bar
        self._sorted = None
        self._agg_cache = {}  # (minutes, date) -> completed bars of a PRIOR session
        self.last_ltt = None
        self.last_vtt = None
        self.last_tick = None
        self.duplicates = 0
        self.out_of_order = 0
        self.covered = []  # [(start, end)) intervals backed by an exchange-candle batch: gaps inside = no trades

    def on_tick(self, ltt: datetime, ltp: float, vtt=None):
        """Returns 'accepted' | 'duplicate' | 'out_of_order' | 'outside_session' (falsy only for accepted=False cases)."""
        ltt = to_ist(ltt)
        open_, close = session_bounds(ltt.date())
        if not (open_ <= ltt < close):
            return TickResult("outside_session")
        sig = (ltt, vtt, ltp)
        if self.last_tick == sig:
            self.duplicates += 1
            return TickResult("duplicate")
        if self.last_ltt is not None and ltt < self.last_ltt:
            self.out_of_order += 1
            return TickResult("out_of_order")
        self.last_tick = sig
        if self.last_ltt is not None and ltt.date() != self.last_ltt.date():
            self.last_vtt = None  # cumulative volume resets each session
        start = bar_start(ltt, 1)
        dv = 0
        partial = False
        if vtt is not None:
            if self.last_vtt is None:
                partial = True
            else:
                dv = max(0, int(vtt) - int(self.last_vtt))
            self.last_vtt = int(vtt)
        b = self.m1.get(start)
        if b is None:
            self.m1[start] = Bar(start, 1, ltp, ltp, ltp, ltp, dv, "ticks", partial)
        elif b.source == "ticks":
            b.high = max(b.high, ltp)
            b.low = min(b.low, ltp)
            b.close = ltp
            b.volume += dv
            b.n += 1
        self.last_ltt = ltt
        return TickResult("accepted")

    def ingest_candle(self, row, source="rest"):
        """Upstox candle array [ts, o, h, l, c, v, oi]; ts is the candle START."""
        start = parse_ts(row[0])
        self.m1[start] = Bar(start, 1, float(row[1]), float(row[2]), float(row[3]), float(row[4]),
                             int(row[5] or 0), source, False)

    def ingest_candles(self, rows, covered_until=None, source="rest"):
        """A batch of exchange candles. Per session date the batch covers [09:15, covered_until or 15:30):
        a minute missing inside it had no trades (resolved). Rows must be COMPLETED minutes."""
        dates = set()
        for row in rows:
            start = parse_ts(row[0])
            if covered_until is not None and start + timedelta(minutes=1) > covered_until:
                continue  # forming/after-cutoff candle: not part of the covered batch
            self.ingest_candle(row, source)
            dates.add(start.date())
        for d in dates:
            open_, close = session_bounds(d)
            end = min(close, covered_until) if covered_until is not None and covered_until.date() == d else close
            self.covered.append((open_, end))
        self._agg_cache = {}

    def is_covered(self, minute_start):
        return any(a <= minute_start < b for a, b in self.covered)

    def coverage(self, start, minutes):
        """(observed, resolved_no_trade, unknown) minute counts for [start, start+minutes)."""
        obs = res = unk = 0
        for k in range(minutes):
            t = start + timedelta(minutes=k)
            if t in self.m1:
                obs += 1
            elif self.is_covered(t):
                res += 1
            else:
                unk += 1
        return obs, res, unk

    def _keys(self):
        if self._sorted is None:
            self._sorted = sorted(self.m1)
        return self._sorted

    def _touch(self, start):
        self._sorted = None
        self._agg_cache = {k: v for k, v in self._agg_cache.items() if k[1] != start.date()}

    def minute_bars(self, as_of: datetime, include_forming=False, limit=None):
        """Completed 1m bars up to as_of (prior sessions included: intraday indicators are continuous)."""
        as_of = to_ist(as_of)
        keys = self._keys()
        cut = as_of if include_forming else as_of - timedelta(minutes=1)
        i = bisect_right(keys, cut)
        sel = keys[max(0, i - limit):i] if limit else keys[:i]
        return [self.m1[k] for k in sel]

    def _aggregate_list(self, bars, minutes):
        groups = {}
        for b in bars:
            groups.setdefault(bar_start(b.start, minutes), []).append(b)
        out = []
        for s in sorted(groups):
            parts = groups[s]
            _obs, res, unk = self.coverage(s, minutes)
            out.append(Bar(s, minutes, parts[0].open, max(p.high for p in parts), min(p.low for p in parts),
                           parts[-1].close, sum(p.volume for p in parts),
                           "rest" if all(p.source == "rest" for p in parts) else "mixed" if any(p.source == "rest" for p in parts) else "ticks",
                           any(p.volume_partial for p in parts), len(parts), unk, res))
        return out

    def aggregate(self, minutes: int, as_of: datetime, history_limit: int = 400, max_prior_sessions: int = 5):
        """Return (completed_bars, forming_bar_or_None) for the as_of session date."""
        as_of = to_ist(as_of)
        if minutes == 1:
            done = self.minute_bars(as_of, limit=history_limit)
            forming = self.m1.get(bar_start(as_of, 1))
            return done, (forming if forming and forming.end > as_of else None)
        keys = self._keys()
        today = as_of.date()
        prior_dates = sorted({k.date() for k in keys if k.date() < today})
        prior = []
        for d in prior_dates[-max_prior_sessions:]:
            ck = (minutes, d)
            if ck not in self._agg_cache:
                self._agg_cache[ck] = self._aggregate_list([self.m1[k] for k in keys if k.date() == d], minutes)
            prior.extend(self._agg_cache[ck])
        lo = bisect_right(keys, datetime.combine(today, datetime.min.time(), as_of.tzinfo) - timedelta(seconds=1))
        hi = bisect_right(keys, as_of)
        todays = self._aggregate_list([self.m1[k] for k in keys[lo:hi]], minutes)
        done = [b for b in todays if b.end <= as_of]
        forming = todays[-1] if todays and todays[-1].end > as_of else None
        return (prior + done)[-history_limit:], forming


def daily_bars_from_candles(rows):
    """Upstox daily candles (newest first) -> oldest-first list of dicts."""
    out = []
    for r in reversed(rows):
        t = parse_ts(r[0])
        out.append({"date": t.date(), "open": float(r[1]), "high": float(r[2]), "low": float(r[3]),
                    "close": float(r[4]), "volume": int(r[5] or 0)})
    return out


def resample_weekly(daily):
    weeks = {}
    for d in daily:
        iso = d["date"].isocalendar()
        weeks.setdefault((iso[0], iso[1]), []).append(d)
    out = []
    for k in sorted(weeks):
        p = weeks[k]
        out.append({"week": k, "date": p[-1]["date"], "open": p[0]["open"], "high": max(x["high"] for x in p),
                    "low": min(x["low"] for x in p), "close": p[-1]["close"], "volume": sum(x["volume"] for x in p)})
    return out
