"""Timestamped evidence adapter for setup-failure exit policies (CORE_DIAMOND_V1 research; paper only, NOT wired).

Builds the evidence object documented in `exit_policies.evaluate` for ONE symbol from timestamped records:

  bars_1m      : [{"symbol", "start", "open", "high", "low", "close", "volume", "final": True, "available_at",
                   optional "revision": int}]
                 available_at = when THIS process first held this FINAL version of the 1m bar (arrival time).
  quotes       : [{"symbol", "ltp", "atp", "ltt", "recv"}]   ltt = exchange last-trade time, recv = local receipt
  no_trade     : [{"symbol", "minute", "available_at", "source"}]  timestamped resolution that a minute had no
                 trades; only RESOLUTION_SOURCES are accepted (e.g. an exchange-candle batch covering it).

Trusted-boundary rules (review REVIEW_E2DC7C8):
1. Availability first. Every record is filtered by available_at/recv <= now BEFORE duplicate detection or
   selection, so records that arrive later can never change an earlier decision.
2. Finality. A 1m bar counts only if final is True, start is minute-aligned and available_at >= start + 1 min.
3. Versions. Among versions available by now: identical copies collapse; distinct `revision` values resolve to
   the highest revision known by now; differing versions without distinct revisions are a conflict (data alarm).
4. Validation. Prices finite, positive, non-boolean, low <= open/close <= high; volume finite and >= 0.
5. Symbol and session binding. Records for another symbol or another session are dropped with an alarm.
6. 5m bar-end VWAP = exchange ATP from a same-session quote whose last trade lies inside
   [bar end - REF_MAX_AGE (one bar), bar end] and that was received by now. Otherwise VWAP is None.
   15m VWAP = m15_session_vwap (cumulative HLC3 x volume over today's completed 15m bars, as
   `indicators.session_vwap`), None if any earlier 15m bar today is incomplete.
7. Aggregate availability = latest of every input used: bar versions, no-trade resolutions, reference quote,
   and (15m) every earlier group that fed the cumulative session VWAP.

Data-alarm contract: any problem makes the affected minute unusable, so its bar is omitted (or its VWAP is None)
and `evaluate` returns UNKNOWN, never INVALID. Every alarm is listed in ev["adapter"]["alarms"]; a consumer must
show a non-empty list as DEGRADED. Malformed records never raise; only programming errors (naive `now`/`entry`,
unknown policy, missing symbol) raise ValueError.
Pure function: no I/O, no clock, no trading state. Extra keys are ignored by evaluate.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from .timeutil import IST, session_bounds
from . import holding_rules as XP

VERSION = "evidence_adapter_v2 2026-11-13"
RESOLUTION_SOURCES = frozenset({"exchange_candle_batch"})
ONE_MIN = timedelta(minutes=1)


def _aware_or_raise(t, what):
    if not _is_aware(t):
        raise ValueError("%s must be a timezone-aware datetime" % what)
    return t.astimezone(IST)


def _is_aware(t):
    return isinstance(t, datetime) and t.tzinfo is not None and t.utcoffset() is not None


def _price(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def _volume(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0


def _bar_problem(b, symbol, open_, close):
    if b.get("symbol") != symbol:
        return "symbol mismatch"
    s, av = b.get("start"), b.get("available_at")
    if not _is_aware(s) or not _is_aware(av):
        return "start/available_at missing or not timezone-aware"
    s = s.astimezone(IST)
    if not (open_ <= s < close):
        return "outside this session"
    if s.second or s.microsecond:
        return "start not minute-aligned"
    if b.get("final") is not True:
        return "not marked final"
    if av.astimezone(IST) < s + ONE_MIN:
        return "available before the minute ended (cannot be final)"
    o, h, lo, c = (b.get(k) for k in ("open", "high", "low", "close"))
    if not all(_price(x) for x in (o, h, lo, c)):
        return "price missing / non-finite / non-positive"
    if not (lo <= min(o, c) and max(o, c) <= h):
        return "impossible OHLC"
    if not _volume(b.get("volume")):
        return "volume missing / negative / non-finite"
    rev = b.get("revision")
    if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool)):
        return "revision must be an integer"
    return None


def _sig(b):
    return tuple(b.get(k) for k in ("open", "high", "low", "close", "volume"))


def build_evidence(policy_id, symbol, entry_time, now, bars_1m, quotes, no_trade=()):
    pol = XP.POLICIES.get(policy_id)
    if not pol or "timeframe" not in pol:
        raise ValueError("policy %s has no timeframe" % policy_id)
    if not isinstance(symbol, str) or not symbol:
        raise ValueError("symbol is required")
    minutes = int(pol["timeframe"][:-1])
    now, entry_time = _aware_or_raise(now, "now"), _aware_or_raise(entry_time, "entry_time")
    open_, close = session_bounds(now.date())
    alarms, excluded = [], []

    # 1+2+4+5) known-by-now, final, valid, same symbol and session; THEN versions per minute
    versions = {}
    for b in bars_1m:
        av = b.get("available_at")
        if _is_aware(av) and av.astimezone(IST) > now:
            continue                                  # not known yet: must not influence anything
        why = _bar_problem(b, symbol, open_, close)
        s = b.get("start")
        tag = s.astimezone(IST).isoformat() if _is_aware(s) else "?"
        if why == "outside this session":
            continue                                  # prior sessions are simply not today's evidence
        if why:
            alarms.append("1m bar %s rejected: %s" % (tag, why))
            if _is_aware(s):
                versions.setdefault(s.astimezone(IST), []).append(None)   # poison that minute
            continue
        versions.setdefault(s.astimezone(IST), []).append(b)

    minute = {}                                       # start -> chosen bar or None (unusable)
    for s, vs in versions.items():
        if any(v is None for v in vs):
            minute[s] = None
            continue
        uniq = {}
        for v in vs:
            uniq.setdefault((v.get("revision"), _sig(v)), v)
        if len(uniq) == 1:
            minute[s] = min(vs, key=lambda v: v["available_at"])
            continue
        revs = [k[0] for k in uniq]
        if None in revs or len(set(revs)) != len(revs):
            alarms.append("1m bar %s: conflicting versions without distinct revisions" % s.isoformat())
            minute[s] = None
            continue
        minute[s] = max(uniq.values(), key=lambda v: v["revision"])

    # no-trade resolutions known by now
    resolved = {}
    for r in no_trade:
        m, av = r.get("minute"), r.get("available_at")
        if not _is_aware(m) or not _is_aware(av):
            alarms.append("no-trade record rejected: minute/available_at not timezone-aware")
            continue
        m, av = m.astimezone(IST), av.astimezone(IST)
        if av > now:
            continue
        if r.get("symbol") != symbol or not (open_ <= m < close) or r.get("source") not in RESOLUTION_SOURCES \
                or av < m + ONE_MIN or m.second or m.microsecond:
            alarms.append("no-trade record %s rejected: symbol/session/source/timing" % m.isoformat())
            continue
        resolved[m] = min(av, resolved.get(m, av))
    for m in resolved:
        if minute.get(m) is not None:
            alarms.append("minute %s has both a bar and a no-trade resolution" % m.isoformat())
            minute[m] = None

    # quotes known by now, same symbol and session, chronologically sane
    qs = []
    for q in quotes:
        ltt, recv = q.get("ltt"), q.get("recv")
        if not _is_aware(ltt) or not _is_aware(recv):
            alarms.append("quote rejected: ltt/recv not timezone-aware")
            continue
        ltt, recv = ltt.astimezone(IST), recv.astimezone(IST)
        if recv > now:
            continue
        if q.get("symbol") != symbol:
            alarms.append("quote rejected: symbol mismatch")
            continue
        if not (open_ <= ltt < close) or recv < ltt:
            continue                                  # other session, or received before it traded: unusable
        if not _price(q.get("ltp")) or not _price(q.get("atp")):
            alarms.append("quote %s rejected: ltp/atp invalid" % ltt.isoformat())
            continue
        qs.append((ltt, recv, q))
    qs.sort(key=lambda x: (x[0], x[1]))

    # 3) aggregate session-aligned bars that ended by now
    out, cum_pv, cum_v, vwap_ok, cum_avail = [], 0.0, 0.0, True, None
    step = timedelta(minutes=minutes)
    start = open_
    while start + step <= min(now, close):
        end = start + step
        parts, avail, complete = [], [], True
        for k in range(minutes):
            t = start + timedelta(minutes=k)
            b = minute.get(t)
            if b is not None:
                parts.append(b)
                avail.append(b["available_at"].astimezone(IST))
            elif t in resolved and t not in minute:
                avail.append(resolved[t])
            else:
                complete = False
        if not complete or not parts:
            excluded.append("%s bar ending %s incomplete, invalid or not yet available"
                            % (pol["timeframe"], end.isoformat()))
            if minutes == 15:
                vwap_ok = False
            start = end
            continue
        h, lo = max(p["high"] for p in parts), min(p["low"] for p in parts)
        c, v = parts[-1]["close"], sum(p["volume"] for p in parts)
        bar = {"end": end, "close": c}
        if minutes == 15:
            cum_pv += (h + lo + c) / 3.0 * v
            cum_v += v
            bar["vwap"] = (cum_pv / cum_v) if (vwap_ok and cum_v) else None
            cum_avail = max([cum_avail] + avail) if cum_avail else max(avail)
            avail.append(cum_avail)          # session VWAP depends on every earlier 15m group today
        else:
            ref = [x for x in qs if end - step <= x[0] < end]   # trades inside this bar only
            if ref:
                ltt, recv, q = ref[-1]
                bar["vwap"], bar["vwap_source_ltt"] = q["atp"], ltt
                avail.append(recv)
            else:
                bar["vwap"], bar["vwap_source_ltt"] = None, None
                excluded.append("5m bar ending %s: no same-session ATP traded within the bar" % end.isoformat())
        bar["available_at"] = max(avail)
        out.append(bar)
        start = end

    quote = None
    if qs:
        ltt, recv, q = qs[-1]
        quote = {"ltp": q["ltp"], "d_vwap": q["atp"], "trade_time": ltt, "received_at": recv}
    return {"now": now, "entry_time": entry_time, "symbol": symbol, "bars": out, "quote": quote,
            "adapter": {"version": VERSION, "policy": policy_id, "alarms": alarms, "excluded": excluded}}
