"""Read-only replay of alternative EXIT rules (research only; never changes the engine, rules or ledger).

Two clearly separated parts, both on Upstox 1-minute candles (no Chartink/Moneycontrol input):

1. POSITIONS - every recorded paper position, entries frozen as recorded; only the exit differs. Variant A is
   reconciled against the recorded exit (reason, time, price) before any alternative is compared.
2. MOVERS (exit stress test) - hindsight-selected biggest movers per session, under two explicit definitions
   (intraday excursion vs close-to-close). A HYPOTHETICAL mechanical entry is placed (first 1m close >= +-2% from the
   previous close, from 09:20) with the production stop shape; by default an entry whose stop would exceed the
   ruleset's maximum stop distance is REJECTED exactly as production does (`--mover-stop-policy clamp` caps it
   instead, labelled). NOT a strategy result: the names are chosen because they moved.

Candles: ledger `candles_1m` (live-persisted) + the app's Upstox caches (data/cache/intraday_prior_<d>.json.gz = complete
REST batches of previous sessions, daily_<d>.json.gz = daily closes). Coverage follows production semantics: inside a
covered REST batch a missing minute had no trades; on ledger-only days a missing minute is UNKNOWN, any 5m/15m bucket
with an unknown minute is incomplete, and indicators that depend on it are unknown (no trail move from them).

Exit chronology mirrors qtn/engine.py at 1m resolution:
  * an exit-family event (live, stored in family_events, strictly after entry) exits at the first trade at/after its
    boundary ~ the open of the bar starting there (production: first tradable quote; candles have no tick times);
  * each bar starting strictly after entry is tested against the stop in force; stop and T2 in the same bar -> stop
    first; a stop fill is min(stop, bar open) less `stop_slippage_pct` (mirrored for shorts);
  * at each bar end B the stop tightens (favourable only) to VWAP - (zone+stop) x ATR when price is beyond it, and to
    breakeven once MFE reached `profit_protection_pct` (or T1 touched) with price beyond entry;
  * from `time_exit_ist` the position exits at that bar's open (last close if no later bar is stored).
Irreducible differences: no tick order inside a minute, no quote receipt times, early-session VWAP uses a 1m-candle
session VWAP proxy instead of Upstox ATP (d_vwap), standing book quantities were never stored (FAST_REVERSAL cannot be
replayed). The reconciliation table shows how far A is from what was recorded.

Variants: A current rule; A-noT2 (A without the T2 liquidation); C ladder; E half at +3%; G tight trail;
TR0/TR05/TR10 trend runner (no T2; from 09:30 trail at m15 session VWAP - 0 / 0.5 / 1.0 x m15 ATR14; before 09:30
the current protective policy). The database is opened with mode=ro and PRAGMA query_only.
Usage: python3 tools/exit_variant_replay.py [--session D ...] [--movers 20] [--out r.json] [--md r.md]
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import random
import sqlite3
import statistics
import sys
from bisect import bisect_right
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import indicators as ind  # noqa: E402
from qtn.ledger import modeled_costs  # noqa: E402
from qtn.timeutil import IST, bar_start, session_bounds  # noqa: E402

LADDER = ((2, .5), (4, .65), (6, .75), (8, .85))  # (peak gain %, share of peak locked)
VARIANTS = {
    "A current (VWAP-1.8xATR trail, BE at +1%, T2 3.4R)": {},
    "A-noT2 (A without T2 liquidation)": {"no_t2": True},
    "C A + profit-lock ladder": {"ladder": LADDER},
    "E A + book half at +3%": {"partial": (3, .5)},
    "G A + tight trail peak-0.5% once peak>=3%": {"tight": (3, .5)},
    "TR0 trend runner: no T2, m15 VWAP trail (0 ATR) from 09:30": {"no_t2": True, "late_buffer_atr": 0.0},
    "TR05 trend runner: no T2, m15 VWAP-0.5xATR from 09:30": {"no_t2": True, "late_buffer_atr": 0.5},
    "TR10 trend runner: no T2, m15 VWAP-1.0xATR from 09:30": {"no_t2": True, "late_buffer_atr": 1.0},
}
SHORT = {name: name.split(" ")[0] for name in VARIANTS}
DEFAULT_RISK = {"zone_atr_multiple": 0.3, "stop_atr_multiple": 1.5, "profit_protection_pct": 1.0,
                "time_exit_ist": "15:20", "stop_slippage_pct": 0.05, "target_r_multiples": [1.6, 3.4],
                "maximum_stop_distance_pct": 2.0}
DEFAULT_ANCHORS = {"early_until_ist": "09:30",
                   "early": {"vwap": "d_vwap", "atr": "m5_atr14"},
                   "late": {"vwap": "m15_session_vwap", "atr": "m15_atr14"}}
DEFAULT_COSTS = {"brokerage_per_order_inr": 20.0, "brokerage_pct_cap": 0.1, "stt_sell_pct": 0.025,
                 "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001, "stamp_buy_pct": 0.003, "gst_pct": 18.0}
MOVER_TRIGGER_PCT = 2.0
MOVER_FROM_IST = "09:20"
SESSION_MINUTES = 375
MIN_POSITIONS, MIN_SESSIONS = 30, 10   # research checkpoints, not proof of edge


class Bar1:
    __slots__ = ("start", "open", "high", "low", "close", "volume", "n", "minutes")

    def __init__(self, start, o, h, l, c, v, n=1, minutes=1):
        self.start, self.open, self.high, self.low, self.close, self.volume = start, o, h, l, c, v
        self.n, self.minutes = n, minutes

    @property
    def end(self):
        return self.start + timedelta(minutes=self.minutes)


def hhmm(t):
    return t.astimezone(IST).strftime("%H:%M")


def full_session(day_bars, covered):
    """A whole session is known if it came from a covered REST batch, or all 375 minutes are present."""
    return bool(day_bars) if covered else len({b.start for b in day_bars}) >= SESSION_MINUTES


def aggregate(bars, minutes, covered_days=()):
    """Session-aligned bars; `n` = minutes present. A bucket is complete if every minute is present, or its day is a
    covered batch (missing minute = no trade)."""
    if minutes == 1:
        return [(b, True) for b in bars]
    groups = collections.OrderedDict()
    for b in bars:
        groups.setdefault(bar_start(b.start, minutes), []).append(b)
    out = []
    for s, p in groups.items():
        bar = Bar1(s, p[0].open, max(x.high for x in p), min(x.low for x in p), p[-1].close, sum(x.volume for x in p),
                   len(p), minutes)
        out.append((bar, len(p) >= minutes or s.date() in covered_days))
    return out


class Levels:
    """VWAP/ATR as of boundary B from bars COMPLETED by B only. Conservative coverage: session VWAP is unknown if any of
    the day's completed buckets is incomplete; ATR14 is unknown if any of its last 14 buckets is incomplete."""

    HORIZON = {"m15": 15, "m5": 5, "m1": 1}

    def __init__(self, bars, covered_days=()):
        self.h = {}
        covered_days = set(covered_days)
        for m in (1, 5, 15):
            agg = aggregate(bars, m, covered_days)
            bs = [b for b, _ok in agg]
            ok = [o for _b, o in agg]
            ends = [b.end for b in bs]
            atr = ind.atr([b.high for b in bs], [b.low for b in bs], [b.close for b in bs], 14)
            bad = [0] * len(bs)
            run = 0
            for i, o in enumerate(ok):            # count of incomplete buckets in the trailing 14
                run += 0 if o else 1
                if i >= 14:
                    run -= 0 if ok[i - 14] else 1
                bad[i] = run
            vwap, day, pv, vv, day_bad = [], None, 0.0, 0.0, False
            for b, o in agg:
                if b.start.date() != day:
                    day, pv, vv, day_bad = b.start.date(), 0.0, 0.0, False
                day_bad = day_bad or not o
                pv += (b.high + b.low + b.close) / 3.0 * b.volume
                vv += b.volume
                vwap.append(None if day_bad or not vv else pv / vv)
            self.h[m] = (bs, ends, [a if (a is not None and bad[i] == 0) else None for i, a in enumerate(atr)], vwap)

    def _idx(self, m, B):
        return bisect_right(self.h[m][1], B) - 1

    def at(self, B, field_vwap, field_atr):
        mv = 1 if field_vwap == "d_vwap" else self.HORIZON[field_vwap.split("_")[0]]
        i = self._idx(mv, B)
        bs, _e, _a, vw = self.h[mv]
        vwap = vw[i] if i >= 0 and bs[i].start.date() == B.astimezone(IST).date() else None
        ma = self.HORIZON[field_atr.split("_")[0]]
        j = self._idx(ma, B)
        atr = self.h[ma][2][j] if j >= 0 else None
        return vwap, atr


def walk(pos, bars, v, risk=None, anchors=None, levels=None, exit_events=None, extra_exits=None):
    """Replay one position under variant v. Returns dict or None (no bars after entry).
    NATIVE_EXIT_LAB_V1 keys (tools/exit_sprint.py; absent = unchanged behaviour): no_exit_family ignores exit-family
    events; extra_exits = [(datetime, reason)] decided at that boundary (exit at the first trade at/after it);
    no_trail keeps Stop0 (no VWAP trail, no breakeven); delayed_trail = {activate_r, update_minutes, atr_mult,
    cost_floor_pct} replaces the trail: inactive until MFE >= activate_r x R on completed 1m bars, then at completed
    update_minutes bar ends stop = max(stop, P(1+floor), best - atr_mult x ATR14(15m)) (favourable only).
    ret: booked % (closed) or marked % (UNRESOLVED); peak: MFE until exit; horizon_peak: MFE until the time exit
    whatever the exit (common denominator for capture); mae: worst adverse excursion until exit."""
    risk = {**DEFAULT_RISK, **(risk or {})}
    anchors = anchors or DEFAULT_ANCHORS
    levels = levels or Levels(bars)
    s = 1 if pos["side"] == "long" else -1
    entry, t0 = pos["entry_price"], pos["entry_time"]
    stop, t1, t2 = pos["initial_stop"], pos.get("target1"), pos.get("target2")
    if v.get("no_t2"):
        t2 = None                                # T1/T2 stay reference milestones only
    mult = risk["zone_atr_multiple"] + risk["stop_atr_multiple"]
    slip = risk.get("stop_slippage_pct", 0) / 100.0
    tx = risk["time_exit_ist"]
    day = t0.astimezone(IST).date()
    path = [b for b in bars if b.start > t0 and b.start.date() == day]
    events = [] if v.get("no_exit_family") else [(e, "EXIT FAMILY") for e in (exit_events or []) if e > t0]
    events = sorted(events + [(e, why) for e, why in (extra_exits or []) if e > t0], key=lambda x: x[0])
    dtr = v.get("delayed_trail")
    risk_r = abs(entry - pos["initial_stop"])
    best, trail_on = entry, False
    g = (lambda price: s * (price / entry - 1) * 100)
    horizon_peak = max([g(b.high if s == 1 else b.low) for b in path if hhmm(b.start) < tx] or [0.0])
    peak, mae, booked, left, protected = 0.0, 0.0, 0.0, 1.0, False
    last = None

    def out(price, reason, t, closed=True):
        return {"ret": booked + left * g(price), "closed": closed, "reason": reason, "peak": peak, "mae": mae,
                "horizon_peak": max(horizon_peak, peak), "exit_time": hhmm(t), "exit_dt": t, "exit_price": price,
                "partial": left < 1.0}

    for i, b in enumerate(path):
        if events and events[0][0] <= b.start:   # exit family fired at a boundary at/before this bar's start
            return out(b.open, events[0][1], b.start)
        if hhmm(b.start) >= tx:                 # time exit: first trade at/after the boundary ~ this bar's open
            return out(b.open, "TIME", b.start)
        fav, adv = (b.high, b.low) if s == 1 else (b.low, b.high)
        stop_hit = s * (adv - stop) <= 0
        t2_hit = t2 is not None and s * (fav - t2) >= 0
        if t1 is not None and s * (fav - t1) >= 0:
            protected = True
        mae = min(mae, g(adv))
        if stop_hit:
            worst = [stop] + ([b.open] if s * (b.open - stop) < 0 else [])
            fill = (min(worst) if s == 1 else max(worst)) * (1 - s * slip)
            peak = max(peak, g(fav))
            return out(fill, "STOP" + (" (AMBIGUOUS WITH T2)" if t2_hit else ""), b.end)
        peak = max(peak, g(fav))
        if t2_hit:
            return out(t2, "T2", b.end)
        if v.get("partial") and left == 1.0 and peak >= v["partial"][0]:
            booked, left = v["partial"][1] * v["partial"][0], 1 - v["partial"][1]
        if peak >= risk["profit_protection_pct"]:
            protected = True
        last = b
        B = b.end
        if dtr or v.get("no_trail"):
            if dtr:
                best = max(best, fav) if s == 1 else min(best, fav)
                if not trail_on and risk_r > 0 and s * (best - entry) / risk_r >= dtr["activate_r"]:
                    trail_on = True
                if trail_on and B.astimezone(IST).minute % dtr["update_minutes"] == 0:
                    _vw, atr15 = levels.at(B, "m15_session_vwap", "m15_atr14")
                    cands = [stop, entry * (1 + s * dtr["cost_floor_pct"] / 100)]
                    if atr15:
                        cands.append(best - s * dtr["atr_mult"] * atr15)
                    stop = max(cands) if s == 1 else min(cands)
            if hhmm(B) >= tx and i + 1 == len(path):
                return out(b.close, "TIME (LAST CLOSE)", B)
            continue
        late = hhmm(B) >= anchors["early_until_ist"]
        a = anchors["late" if late else "early"]
        cands = [stop]
        vw, atr = levels.at(B, a["vwap"], a["atr"])
        if vw and atr:
            k = v["late_buffer_atr"] if (late and "late_buffer_atr" in v) else mult
            prop = vw - s * atr * k
            if prop > 0 and s * (b.close - prop) > 0:
                cands.append(prop)
        if protected and s * (b.close - entry) > 0:
            cands.append(entry)
        if v.get("tight") and peak >= v["tight"][0]:
            cands.append(entry * (1 + s * (peak - v["tight"][1]) / 100))
        for lvl, share in v.get("ladder", ()):
            if peak >= lvl:
                cands.append(entry * (1 + s * share * peak / 100))
        stop = max(cands) if s == 1 else min(cands)   # favourable only; applies to later bars
        if hhmm(B) >= tx and i + 1 == len(path):
            return out(b.close, "TIME (LAST CLOSE)", B)
    if last is None:
        return None
    return out(last.close, "UNRESOLVED", last.end, closed=False)


def _rnd(x, k=2):
    return None if x is None else round(x, k)


def bootstrap_ci(diffs, clusters=None, n=2000, seed=7):
    """90% percentile CI of the mean paired difference; resamples sessions (clusters) when >= 5 exist."""
    if len(diffs) < 2:
        return None
    rng = random.Random(seed)
    if clusters and len(set(clusters)) >= 5:
        by = collections.defaultdict(list)
        for d, c in zip(diffs, clusters):
            by[c].append(d)
        keys = list(by)
        means = []
        for _ in range(n):
            pick = [x for k in (rng.choice(keys) for _ in keys) for x in by[k]]
            means.append(statistics.mean(pick))
        unit = "session-clustered"
    else:
        means = [statistics.mean(rng.choice(diffs) for _ in diffs) for _ in range(n)]
        unit = "trade-level (fewer than 5 sessions: ignores within-session correlation)"
    means.sort()
    return {"lo": _rnd(means[int(0.05 * n)], 3), "hi": _rnd(means[int(0.95 * n)], 3), "unit": unit}


def stats(res, costs=None):
    """Closed (booked) and open (marked) results are never mixed under one name. Notional weights use quantity x entry
    when present; costs only exist for closed trades."""
    closed = [x for x in res if x["closed"]]
    opened = [x for x in res if not x["closed"]]
    b = [x["ret"] for x in closed]
    m = [x["ret"] for x in res]
    give = [x["peak"] - x["ret"] for x in closed if x["peak"] >= 3]
    cap_h = [x["ret"] / x["horizon_peak"] for x in closed if x.get("horizon_peak", 0) >= 3]
    big = [x for x in res if x["peak"] >= 8]
    w = [x.get("weight", 1.0) for x in res]
    W = sum(w) or 1.0
    pnl = [x["ret"] / 100 * wi for x, wi in zip(res, w)]
    cost = sum(x.get("cost", 0.0) for x in closed)
    cum = dd = top = 0.0
    for x, p in sorted(zip(res, pnl), key=lambda z: str(z[0].get("exit_dt", ""))):
        cum += p
        top = max(top, cum)
        dd = min(dd, cum - top)
    return {"n": len(res), "closed": len(closed), "open": len(opened),
            "closed_win_pct": _rnd(100 * sum(x > 0 for x in b) / len(b), 1) if b else None,
            "booked_mean_pct": _rnd(statistics.mean(b)) if b else None,
            "booked_median_pct": _rnd(statistics.median(b)) if b else None,
            "open_positive_pct": _rnd(100 * sum(x["ret"] > 0 for x in opened) / len(opened), 1) if opened else None,
            "marked_mean_pct": _rnd(statistics.mean(m)) if m else None,
            "weighted_gross_pct": _rnd(100 * sum(pnl) / W, 3) if res else None,
            "weighted_net_closed_costs_pct": _rnd(100 * (sum(pnl) - cost) / W, 3) if res else None,
            "max_drawdown_pct_of_notional": _rnd(100 * dd / W, 3) if res else None,
            "mean_mfe_pct": _rnd(statistics.mean(x["peak"] for x in res)) if res else None,
            "mean_mae_pct": _rnd(statistics.mean(x.get("mae", 0.0) for x in res)) if res else None,
            "peak3_n": len(give), "peak3_mean_giveback_pct": _rnd(statistics.mean(give)) if give else None,
            "horizon_capture_n": len(cap_h), "horizon_capture": _rnd(statistics.mean(cap_h)) if cap_h else None,
            "peak8_n": len(big), "peak8_booked_or_marked": [_rnd(x["ret"]) for x in big],
            "peak8_peak": [_rnd(x["peak"]) for x in big],
            "exits": dict(collections.Counter(x["reason"] for x in res))}


# ---------------------------------------------------------------- data (read-only)

def open_ro(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    return db


def load_rulesets(db):
    out = {}
    for h, rid, ver, role, js in db.execute("SELECT config_hash, ruleset_id, version, role, ruleset_json FROM rulesets"):
        try:
            rs = json.loads(js or "{}")
        except ValueError:
            rs = {}
        e = rs.get("entry", {})
        anchors = dict(DEFAULT_ANCHORS)
        if e.get("anchors"):
            anchors.update(early=e["anchors"]["early"], late=e["anchors"]["late"],
                           early_until_ist=e.get("early_until_ist", "09:30"))
        out[h] = {"ruleset_id": rid, "version": ver, "role": role, "risk": rs.get("risk", {}), "anchors": anchors,
                  "exit_families": e.get("exit_families", {}), "costs": rs.get("costs", DEFAULT_COSTS),
                  "sid": "%s@%s" % (rid, h)}
    return out


def load_positions(db, sessions=None):
    q, args = "SELECT payload_json FROM positions", ()
    if sessions:
        q += " WHERE session_date IN (%s)" % ",".join("?" * len(sessions))
        args = tuple(sessions)
    out = []
    for (js,) in db.execute(q + " ORDER BY session_date, id", args):
        p = json.loads(js)
        if p.get("entry_price") and p.get("entry_time") and p.get("initial_stop"):
            p["entry_time"] = datetime.fromisoformat(p["entry_time"]).astimezone(IST)
            out.append(p)
    return out


def load_exit_events(db, sid, session, symbol, families):
    if not families:
        return []
    rows = db.execute("SELECT event_time FROM family_events WHERE strategy=? AND session_date=? AND symbol=? AND live=1 "
                      "AND family IN (%s)" % ",".join("?" * len(families)), (sid, session, symbol, *families))
    return sorted(datetime.fromisoformat(t).astimezone(IST) for (t,) in rows)


def event_coverage(db):
    return {d: n for d, n in db.execute("SELECT session_date, SUM(live) FROM family_events GROUP BY session_date")}


class CandleStore:
    """Union of ledger candles_1m and the app's Upstox caches; the ledger wins on overlap. Read-only.
    Cache days are complete REST batches (covered); ledger-only days are not."""

    def __init__(self, db, cache_dir=None):
        self.db, self.cache_dir = db, Path(cache_dir) if cache_dir else None
        self._intra, self._daily, self._bars, self._cov = {}, {}, {}, {}
        self.cache_files = []
        if self.cache_dir and self.cache_dir.is_dir():
            for f in sorted(self.cache_dir.glob("intraday_prior_*.json.gz")):
                self.cache_files.append(f.name)
                for k, rows in self._read(f).items():
                    d = self._intra.setdefault(k, {})
                    for r in rows:
                        d[r[0]] = r
            for f in sorted(self.cache_dir.glob("daily_*.json.gz")):
                self.cache_files.append(f.name)
                for k, rows in self._read(f).items():
                    d = self._daily.setdefault(k, {})
                    for r in rows:
                        d[r[0][:10]] = r[4]

    @staticmethod
    def _read(f):
        try:
            return json.loads(gzip.decompress(f.read_bytes()))
        except (OSError, ValueError):
            return {}

    def keys(self):
        ks = {k for (k,) in self.db.execute("SELECT DISTINCT instrument_key FROM candles_1m")}
        return sorted(ks | set(self._intra))

    def covered_days(self, key):
        if key not in self._cov:
            self._cov[key] = {datetime.fromisoformat(t).date() for t in self._intra.get(key, {})}
        return self._cov[key]

    def bars(self, key):
        if key not in self._bars:
            rows = {r[0]: r for r in self._intra.get(key, {}).values()}
            for t, o, h, l, c, v in self.db.execute(
                    "SELECT start_ist, o, h, l, c, v FROM candles_1m WHERE instrument_key=?", (key,)):
                rows[t] = (t, o, h, l, c, v)
            bs = [Bar1(datetime.fromisoformat(r[0]).astimezone(IST), *map(float, r[1:5]), int(r[5] or 0))
                  for r in rows.values()]
            self._bars[key] = sorted(bs, key=lambda b: b.start)
        return self._bars[key]

    def sessions(self):
        days = {d for (d,) in self.db.execute("SELECT DISTINCT substr(start_ist,1,10) FROM candles_1m")}
        for d in self._intra.values():
            days |= {t[:10] for t in d}
        return sorted(days)

    def prev_close(self, key, day):
        """Previous session's close: daily cache first, else the last stored 1m close before `day`."""
        prior = [d for d in self._daily.get(key, {}) if d < day]
        if prior:
            return self._daily[key][max(prior)], "daily candle"
        bs = [b for b in self.bars(key) if b.start.date().isoformat() < day]
        return (bs[-1].close, "last prior 1m close") if bs else (None, None)


# ---------------------------------------------------------------- replays

def category(reason):
    r = str(reason or "").upper()
    for k in ("EXIT FAMILY", "T2", "TIME"):
        if r.startswith(k):
            return k
    return "STOP" if "STOP" in r else r or "OPEN"


def reconcile(p, r):
    """Recorded production exit vs replayed A for one position."""
    rec = {"symbol": p["symbol"], "strategy": p.get("strategy"), "recorded_state": p.get("paper_state"),
           "recorded_reason": p.get("exit_reason"), "recorded_time": (p.get("exit_time") or "")[11:16] or None,
           "recorded_pct": p.get("booked_pct") if p.get("return_frozen") else None,
           "replay_reason": r["reason"] if r else None, "replay_time": r["exit_time"] if r else None,
           "replay_pct": _rnd(r["ret"], 4) if r else None}
    if not p.get("return_frozen"):
        rec["match"] = "OPEN IN LEDGER" + (" / replay still open" if r and not r["closed"] else
                                           " / replay CLOSED (%s %s)" % (r["reason"], r["exit_time"]) if r else "")
        return rec
    if r is None or not r["closed"]:
        rec["match"] = "MISMATCH: replay has no exit"
        return rec
    same_reason = category(p["exit_reason"]) == category(r["reason"])
    dt = abs((datetime.fromisoformat(p["exit_time"]) - r["exit_dt"]).total_seconds()) / 60
    dp = abs((p.get("booked_pct") or 0) - r["ret"])
    rec["minutes_apart"], rec["pct_apart"] = round(dt, 1), round(dp, 3)
    rec["match"] = "MATCH" if same_reason and dt <= 2 and dp <= 0.15 else (
        "REASON MATCH, TIME/PRICE DIFFER" if same_reason else "MISMATCH")
    rec["match_grade"] = match_grade(same_reason, dt, dp)
    rec["basis"] = "recorded = live tick observation; replay = reconstructed from stored 1m bars (hindsight bar set)"
    return rec


def match_grade(same_reason, minutes_apart, pct_apart):
    """EXACT: same reason, exit within the same minute and return equal to 0.005 pct-pt (price rounding).
    TOLERANCE: same reason, <= 2 min and <= 0.15 pct-pt (the MATCH definition). REASON_ONLY / MISMATCH otherwise."""
    if not same_reason:
        return "MISMATCH"
    if minutes_apart < 1 and pct_apart <= 0.005:
        return "EXACT"
    return "TOLERANCE" if minutes_apart <= 2 and pct_apart <= 0.15 else "REASON_ONLY"


def replay_positions(db, store, rulesets, sessions=None):
    positions = load_positions(db, sessions)
    report, lv, recon = {}, {}, []
    for p in positions:
        meta = rulesets.get(p.get("ruleset_hash"), {})
        label = "%s (%s)" % (meta.get("ruleset_id", p.get("strategy", "?")), p.get("ruleset_hash", "?"))
        key = p["instrument_key"]
        bars = store.bars(key)
        lv.setdefault(key, Levels(bars, store.covered_days(key)))
        fams = (meta.get("exit_families") or {}).get(p["side"], [])
        evs = load_exit_events(db, meta.get("sid", ""), p["session_date"], p["symbol"], fams)
        w = p.get("quantity", 100) * p["entry_price"]
        for name, v in VARIANTS.items():
            r = walk(p, bars, v, meta.get("risk"), meta.get("anchors"), lv[key], evs)
            if r is None:
                continue
            r.update(symbol=p.get("symbol"), session=p.get("session_date"), weight=w)
            if r["closed"]:
                q = dict(p, return_frozen=True, exit_price=r["exit_price"], quantity=p.get("quantity", 100))
                r["cost"] = (modeled_costs(q, meta.get("costs") or DEFAULT_COSTS) or {}).get("total", 0.0)
            report.setdefault(label, {}).setdefault(name, []).append(r)
            if name == next(iter(VARIANTS)):
                recon.append(reconcile(p, r))
        if not any(x["symbol"] == p["symbol"] and x["strategy"] == p.get("strategy") for x in recon):
            recon.append(reconcile(p, None))
    return positions, report, recon


def paired_vs_a(groups):
    """Mean paired difference (variant - A) on identical entries, with a bootstrap CI."""
    a_name = next(iter(VARIANTS))
    out = {}
    for label, d in groups.items():
        a = {(x["symbol"], x["session"]): x for x in d.get(a_name, [])}
        out[label] = {}
        for name, rs in d.items():
            if name == a_name:
                continue
            pairs = [(r["ret"] - a[(r["symbol"], r["session"])]["ret"], r["session"]) for r in rs
                     if (r["symbol"], r["session"]) in a]
            if not pairs:
                continue
            diffs = [x for x, _ in pairs]
            out[label][SHORT[name]] = {"n": len(diffs), "mean_diff_pts": _rnd(statistics.mean(diffs), 3),
                                       "ci90": bootstrap_ci(diffs, [c for _, c in pairs])}
    return out


def hypothetical_entry(bars_day, prev_close, side, levels, risk, anchors, stop_policy="reject"):
    """First 1m close from MOVER_FROM_IST at/beyond +-MOVER_TRIGGER_PCT of prev close, with the production stop shape.
    Returns (entry or None, reason)."""
    s = 1 if side == "long" else -1
    risk = {**DEFAULT_RISK, **(risk or {})}
    for b in bars_day:
        if hhmm(b.start) < MOVER_FROM_IST or hhmm(b.end) >= risk["time_exit_ist"]:
            continue
        if s * (b.close / prev_close - 1) * 100 < MOVER_TRIGGER_PCT:
            continue
        q, B = b.close, b.end
        a = anchors["early" if hhmm(B) < anchors["early_until_ist"] else "late"]
        vw, atr = levels.at(B, a["vwap"], a["atr"])
        if not (vw and atr):
            return None, "VWAP/ATR UNKNOWN AT TRIGGER"
        st = vw - s * atr * (risk["zone_atr_multiple"] + risk["stop_atr_multiple"])
        if s * (q - st) <= 0:
            return None, "PRICE NOT BEYOND STOP LEVEL"
        cap = risk["maximum_stop_distance_pct"]
        if 100 * s * (q - st) / q > cap:
            if stop_policy == "reject":
                return None, "STOP DISTANCE > %.1f%% (production rejects)" % cap
            st = q * (1 - s * cap / 100)
        r = s * (q - st)
        t1, t2 = (q + s * r * m for m in risk["target_r_multiples"])
        return {"side": side, "entry_price": q, "entry_time": B - timedelta(seconds=1), "initial_stop": st,
                "target1": t1, "target2": t2}, "ENTERED"
    return None, "NO TRIGGER"


def replay_movers(store, sessions, top_n, risk, anchors, names=None, db=None, sid=None, exit_fams=None,
                  stop_policy="reject"):
    """Per session, two definitions: EXCURSION (day high/low vs prev close) and CLOSE (close vs prev close)."""
    names = names or {}
    report = {}
    picks = {}
    for day in sessions:
        rows = []
        for key in store.keys():
            day_bars = [b for b in store.bars(key) if b.start.date().isoformat() == day]
            covered = datetime.fromisoformat(day).date() in store.covered_days(key)
            if not full_session(day_bars, covered):
                continue
            pc, pc_src = store.prev_close(key, day)
            if not pc:
                continue
            gap = 100 * (day_bars[0].open / pc - 1)
            rows.append({"key": key, "symbol": names.get(key, key), "prev_close": pc, "prev_close_source": pc_src,
                         "gap_pct": round(gap, 2), "possible_corporate_action": abs(gap) >= 15,
                         "high_pct": round(100 * (max(b.high for b in day_bars) / pc - 1), 2),
                         "low_pct": round(100 * (min(b.low for b in day_bars) / pc - 1), 2),
                         "close_pct": round(100 * (day_bars[-1].close / pc - 1), 2), "bars": day_bars,
                         "source": "cache batch" if covered else "ledger (375/375 minutes)"})
        defs = {"EXCURSION": (sorted(rows, key=lambda r: -r["high_pct"])[:top_n], sorted(rows, key=lambda r: r["low_pct"])[:top_n]),
                "CLOSE": (sorted(rows, key=lambda r: -r["close_pct"])[:top_n], sorted(rows, key=lambda r: r["close_pct"])[:top_n])}
        picks[day] = {"instruments_with_full_day": len(rows)}
        for dname, (gainers, losers) in defs.items():
            picks[day][dname] = {"gainers": [], "losers": []}
            for side, group, pk in (("long", gainers, "gainers"), ("short", losers, "losers")):
                label = "%s · %s" % (dname, "long (gainers)" if side == "long" else "short (losers)")
                for r in group:
                    bars = store.bars(r["key"])
                    levels = Levels(bars, store.covered_days(r["key"]))
                    e, why = hypothetical_entry(r["bars"], r["prev_close"], side, levels, risk, anchors, stop_policy)
                    rec = {k: r[k] for k in ("symbol", "high_pct", "low_pct", "close_pct", "gap_pct", "prev_close_source",
                                             "possible_corporate_action", "source")}
                    rec["entry_status"] = why
                    rec["entry"] = None
                    if e is not None:
                        evs = load_exit_events(db, sid, day, r["symbol"], (exit_fams or {}).get(side, [])) if db and sid else []
                        rec["entry"] = {"time": hhmm(e["entry_time"] + timedelta(seconds=1)), "price": e["entry_price"],
                                        "stop": round(e["initial_stop"], 2), "exit_family_events": len(evs)}
                        rec["variants"] = {}
                        for name, v in VARIANTS.items():
                            res = walk(e, bars, v, risk, anchors, levels, evs)
                            if res is None:
                                continue
                            res.update(symbol=r["symbol"], session=day, weight=1.0)
                            report.setdefault(label, {}).setdefault(name, []).append(res)
                            rec["variants"][SHORT[name]] = {"ret": round(res["ret"], 2), "peak": round(res["peak"], 2),
                                                            "exit": res["reason"], "at": res["exit_time"]}
                    picks[day][dname][pk].append(rec)
    return report, picks


def verdict(groups):
    lines = []
    a_name = next(iter(VARIANTS))
    for label, d in groups.items():
        a = d.get(a_name)
        if not a or not a["n"]:
            continue
        key = lambda n: (d[n]["weighted_gross_pct"] if d[n]["weighted_gross_pct"] is not None else -1e9)  # noqa: E731
        best = max((n for n in d if n != a_name and d[n]["n"]), default=None, key=key)
        if best is None:
            continue
        b = d[best]
        lines.append("%s: highest weighted gross is %s %+.3f%% vs A %+.3f%%; closed win %s%% vs %s%%; max drawdown %s vs %s "
                     "(%% of notional); horizon capture %s vs %s; n=%d (%d closed)." % (
                         label, SHORT[best], b["weighted_gross_pct"], a["weighted_gross_pct"], b["closed_win_pct"],
                         a["closed_win_pct"], b["max_drawdown_pct_of_notional"], a["max_drawdown_pct_of_notional"],
                         b["horizon_capture"], a["horizon_capture"], a["n"], a["closed"]))
    return lines


def build_report(db_path, cache_dir, sessions=None, top_n=20, names=None, universe=None, stop_policy="reject"):
    db = open_ro(db_path)
    store = CandleStore(db, cache_dir)
    rulesets = load_rulesets(db)
    main = next((m for m in rulesets.values() if m["role"] == "MAIN"), {})
    pos_list, pos_rep, recon = replay_positions(db, store, rulesets, sessions)
    mover_sessions = sessions or store.sessions()
    mov_rep, picks = replay_movers(store, mover_sessions, top_n, main.get("risk"), main.get("anchors"), names, db,
                                   main.get("sid"), main.get("exit_families"), stop_policy) if top_n else ({}, {})
    pos_stats = {k: {n: stats(v) for n, v in d.items()} for k, d in pos_rep.items()}
    mov_stats = {k: {n: stats(v) for n, v in d.items()} for k, d in mov_rep.items() if d}
    pos_sessions = sorted({p["session_date"] for p in pos_list})
    n_closed = sum(1 for p in pos_list if p.get("return_frozen"))
    enough = len(pos_list) >= MIN_POSITIONS and len(pos_sessions) >= MIN_SESSIONS
    matches = collections.Counter(r["match"].split(" (")[0].split(" /")[0] for r in recon)
    decision = ("KEEP MAIN. %d positions over %d sessions meet the minimum research checkpoint; any alternative still runs "
                "as a PAPER CHALLENGER only and needs out-of-sample sessions." % (len(pos_list), len(pos_sessions)) if enough
                else "KEEP MAIN / PAPER CHALLENGER ONLY: %d recorded positions (%d closed) over %d session(s); minimum "
                "research checkpoint is %d positions over %d sessions (not proof of edge)." % (
                    len(pos_list), n_closed, len(pos_sessions), MIN_POSITIONS, MIN_SESSIONS))
    return {"generated_ist": datetime.now(IST).isoformat(timespec="seconds"), "db": str(db_path),
            "decision": decision, "universe": universe,
            "data": {"cache_files": store.cache_files, "exit_family_live_events_by_session": event_coverage(db)},
            "positions": {"count": len(pos_list), "closed": n_closed, "open": len(pos_list) - n_closed,
                          "sessions": pos_sessions,
                          "entry_range": [min(p["entry_time"] for p in pos_list).isoformat(),
                                          max(p["entry_time"] for p in pos_list).isoformat()] if pos_list else None,
                          "by_ruleset": pos_stats, "paired_vs_A": paired_vs_a(pos_rep), "verdict": verdict(pos_stats),
                          "reconciliation": {"summary": dict(matches), "rows": recon}},
            "movers": {"sessions": mover_sessions, "top_n": top_n, "trigger_pct": MOVER_TRIGGER_PCT,
                       "stop_policy": stop_policy, "ruleset": main.get("ruleset_id"), "by_definition": mov_stats,
                       "paired_vs_A": paired_vs_a(mov_rep), "verdict": verdict(mov_stats), "picks": picks},
            "ladder": LADDER}


def markdown(rep):
    L = ["# Exit variant review - generated %s IST" % rep["generated_ist"][:16].replace("T", " "), "",
         "**Decision:** " + rep["decision"], ""]
    u = rep.get("universe") or {}
    L += ["Universe: %s (%s members, sha %s, built %s). Current membership only: survivorship bias across sessions." % (
        u.get("index", "?"), u.get("constituent_count", "?"), str(u.get("constituents_sha256", "?"))[:12], u.get("built_at_ist", "?")),
        "Candle sources: ledger candles_1m + %s." % (", ".join(rep["data"]["cache_files"]) or "no caches"),
        "Live exit-family events stored per session: %s." % rep["data"]["exit_family_live_events_by_session"], "",
        "Variants: " + "; ".join(VARIANTS) + ".",
        "booked = closed trades only; marked = includes UNRESOLVED marks at the last candle (not booked). Weighted = quantity x "
        "entry weighted, gross; net deducts modeled costs of closed trades only (indicative rates). Horizon capture = booked / "
        "MFE until 15:20 regardless of exit (common denominator).", ""]

    def table(groups):
        out = []
        for k, d in groups.items():
            out += ["### " + k, "", "| variant | n | closed | closed win % | booked mean % | open + % | marked mean % | weighted gross % "
                    "| net % | max DD % | MFE / MAE | peak>=3: n / giveback | horizon capture | exits |",
                    "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
            for n, s in d.items():
                out.append("| %s | %d | %d | %s | %s | %s | %s | %s | %s | %s | %s / %s | %d / %s | %s (n=%d) | %s |" % (
                    SHORT[n], s["n"], s["closed"], s["closed_win_pct"], s["booked_mean_pct"], s["open_positive_pct"],
                    s["marked_mean_pct"], s["weighted_gross_pct"], s["weighted_net_closed_costs_pct"],
                    s["max_drawdown_pct_of_notional"], s["mean_mfe_pct"], s["mean_mae_pct"], s["peak3_n"],
                    s["peak3_mean_giveback_pct"], s["horizon_capture"], s["horizon_capture_n"],
                    ", ".join("%s %d" % kv for kv in s["exits"].items())))
            out.append("")
        return out

    def paired(pv):
        out = []
        for k, d in pv.items():
            if d:
                out.append("- %s, paired vs A on identical entries: " % k + "; ".join(
                    "%s %+.3f pts (90%% CI %s..%s, %s)" % (n, x["mean_diff_pts"], (x["ci90"] or {}).get("lo"),
                                                          (x["ci90"] or {}).get("hi"), "n=%d" % x["n"]) for n, x in d.items()))
        return out

    P = rep["positions"]
    L += ["## 1. Recorded paper positions: %d (%d closed, %d open) · sessions %s · entries %s" % (
        P["count"], P["closed"], P["open"], ", ".join(P["sessions"]) or "none",
        " .. ".join(x[:16] for x in P["entry_range"]) if P["entry_range"] else "-"), ""]
    if P["count"]:
        rc = P["reconciliation"]
        L += ["### Baseline reconciliation (replayed A vs recorded production exit)", "",
              "Summary: %s. MATCH = same reason, within 2 min and 0.15 pts." % rc["summary"], "",
              "| strategy | symbol | recorded | replay A | match |", "|---|---|---|---|---|"]
        for r in rc["rows"]:
            L.append("| %s | %s | %s %s %s | %s %s %s | %s |" % (r["strategy"], r["symbol"], r["recorded_reason"] or r["recorded_state"],
                                                              r["recorded_time"] or "", r["recorded_pct"] if r["recorded_pct"] is not None else "",
                                                              r["replay_reason"], r["replay_time"], r["replay_pct"], r["match"]))
        L += [""] + table(P["by_ruleset"]) + ["- " + v for v in P["verdict"]] + paired(P["paired_vs_A"])
    else:
        L += ["No recorded positions yet - nothing to replay.", ""]
    M = rep["movers"]
    L += ["", "## 2. Exit stress test on hindsight-selected movers (hypothetical entries, NOT a strategy result)", "",
          "Sessions %s. Top %d per side under EXCURSION (day high/low vs previous close) and CLOSE (close vs previous close). "
          "Entry at the first 1m close >= %.1f%% from the previous close (from %s); stop policy: %s. Prev close from the daily "
          "candle (adjustment status not documented by the cache; |gap| >= 15%% is flagged as a possible corporate action)." % (
              ", ".join(M["sessions"]), M["top_n"], M["trigger_pct"], MOVER_FROM_IST, M["stop_policy"]), ""]
    L += table(M["by_definition"]) + ["- " + v for v in M["verdict"]] + paired(M["paired_vs_A"]) + [""]
    for day, p in M["picks"].items():
        for dname in ("EXCURSION", "CLOSE"):
            if dname not in p:
                continue
            L += ["### %s · %s (%d instruments with a full day)" % (day, dname, p["instruments_with_full_day"]), "",
                  "| side | symbol | high % | low % | close % | gap % | entry | A | TR05 | G |", "|---|---|---|---|---|---|---|---|---|---|"]
            for side in ("gainers", "losers"):
                for r in p[dname][side]:
                    v = r.get("variants", {})
                    cell = lambda x: "%+.2f (pk %.1f, %s %s)" % (v[x]["ret"], v[x]["peak"], v[x]["exit"][:4], v[x]["at"]) if x in v else "-"  # noqa: E731
                    ent = "%s @ %s" % (r["entry"]["time"], r["entry"]["price"]) if r["entry"] else r["entry_status"]
                    L.append("| %s | %s%s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                        side, r["symbol"], " (CA?)" if r["possible_corporate_action"] else "", r["high_pct"], r["low_pct"],
                        r["close_pct"], r["gap_pct"], ent, cell("A"), cell("TR05"), cell("G")))
            L.append("")
    return "\n".join(L)


def load_universe(path):
    try:
        u = json.loads(Path(path).read_text())
        return {m["instrument_key"]: m["symbol"] for m in u["members"]}, u.get("version", {})
    except (OSError, ValueError, KeyError):
        return {}, {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "data" / "quanttrade_next.sqlite3"))
    ap.add_argument("--cache-dir", default=str(ROOT / "data" / "cache"))
    ap.add_argument("--universe", default=str(ROOT / "data" / "universe_current.json"))
    ap.add_argument("--session", action="append", help="session date (repeatable); default: every stored session")
    ap.add_argument("--movers", type=int, default=20, help="top N per side per definition per session (0 = skip)")
    ap.add_argument("--mover-stop-policy", choices=("reject", "clamp"), default="reject")
    ap.add_argument("--out", help="JSON report path")
    ap.add_argument("--md", help="Markdown report path")
    a = ap.parse_args()
    names, uni = load_universe(a.universe)
    rep = build_report(a.db, a.cache_dir, a.session, a.movers, names, uni, a.mover_stop_policy)
    md = markdown(rep)
    if a.out:
        Path(a.out).write_text(json.dumps(rep, indent=1, default=str))
    if a.md:
        Path(a.md).write_text(md)
    print(md)


if __name__ == "__main__":
    main()
