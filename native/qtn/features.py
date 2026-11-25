"""Feature snapshot per instrument at an evaluation instant `as_of` (completed bars only; no look-ahead).

Each value is a float, or None. `status[name]` explains every None:
  UNAVAILABLE  - the data does not exist in Upstox feeds (Chartink order/trade-book classification metrics)
  EARLY_SESSION- 15m fields before 09:30 (first 15m bar not complete) - by rule, not by accident
  INSUFFICIENT - not enough history for the indicator window
  MISSING      - data expected but not received (stale feed, failed backfill)
  INCOMPLETE_COVERAGE - the bar(s) behind the value have minutes that were never observed and are not proven
                 no-trade minutes (see bars.py COVERAGE); dependent rules evaluate UNKNOWN
  UNAVAILABLE_ASOF - a quote-only field (exchange ATP, vtt, day OHLC) with no quote traded at/before the boundary
Daily-timeframe fields include today's in-progress session (live LTP as close, vtt as volume, atp as VWAP), the
convention scanners use for "daily" during market hours. Intraday indicators are continuous across sessions.
"""
from __future__ import annotations

from . import indicators as ind
from .timeutil import session_bounds, to_ist
from datetime import timedelta

UNAVAILABLE_FIELDS = [
    # Chartink trade/order-book classification metrics: not derivable from Upstox OHLCV/LTP/depth.
    "d_buy_qty", "d_sell_qty", "d_buy_sell_qty_ratio", "d_buy_vwap", "d_sell_vwap", "d_buy_trades", "d_sell_trades",
    "d_buy_sell_trade_ratio", "d_buy_avg_qty", "d_sell_avg_qty",
    "m5_buy_qty", "m5_sell_qty", "m5_buy_sell_qty_ratio", "m5_buy_vwap", "m5_sell_vwap", "m5_buy_sell_trade_ratio",
    "m1_buy_orders_qty", "m1_sell_orders_qty", "m1_buy_sell_orders_ratio", "m1_buy_qty", "m1_sell_qty",
    # Fundamentals / delivery: not in Upstox market-data feed (would need a separate licensed source).
    "market_cap", "delivery_pct", "ttm_eps", "ttm_pe", "book_value", "pb", "roce", "ronw", "debt_equity",
    "stock_vs_sector_pct",
]


class Snapshot(dict):
    def __init__(self):
        super().__init__()
        self.status = {}

    def put(self, name, value, reason="INSUFFICIENT"):
        self[name] = value
        if value is None:
            self.status[name] = reason


def _series(bars):
    return ([b.open for b in bars], [b.high for b in bars], [b.low for b in bars], [b.close for b in bars],
            [float(b.volume) for b in bars])


_INTRADAY_KEYS = ("open", "high", "low", "close", "vol", "close_1", "high_1", "low_1", "open_1", "vol_sma10",
                  "vol_sma20", "ema20", "ema20_1", "ema50", "atr14", "supertrend_7_3", "session_vwap")


def _latest_window_ok(ib, bars, minutes, as_of):
    """The newest completed window must be the bar we hold, or a proven no-trade window."""
    if ib is None:
        return True
    from .timeutil import bar_start
    expected_start = bar_start(as_of - timedelta(minutes=minutes), minutes) if minutes > 1 else as_of - timedelta(minutes=1)
    open_, _ = session_bounds(as_of.date())
    if expected_start < open_:
        return True  # nothing of today completed yet: prior-session bars are the latest legitimately
    if bars and bars[-1].start == expected_start:
        return bars[-1].complete
    obs, _res, unk = ib.coverage(expected_start, minutes)
    return unk == 0 and obs == 0  # whole window proven no-trade -> latest bar really is the older one


def _intraday(snap, prefix, bars, need_ema=False, need_atr=False, need_st=False, ib=None, minutes=1, as_of=None):
    if bars and as_of is not None and not _latest_window_ok(ib, bars, minutes, as_of):
        for k in _INTRADAY_KEYS:
            snap.put("%s_%s" % (prefix, k), None, "INCOMPLETE_COVERAGE")
        return
    if not bars:
        for k in ("open", "high", "low", "close", "vol", "close_1", "high_1", "low_1", "vol_sma10", "vol_sma20"):
            snap.put("%s_%s" % (prefix, k), None, "MISSING")
        return
    o, h, l, c, v = _series(bars)
    snap.put(prefix + "_open", o[-1])
    snap.put(prefix + "_high", h[-1])
    snap.put(prefix + "_low", l[-1])
    snap.put(prefix + "_close", c[-1])
    snap.put(prefix + "_vol", v[-1])
    snap.put(prefix + "_close_1", ind.last(c, 1))
    snap.put(prefix + "_high_1", ind.last(h, 1))
    snap.put(prefix + "_low_1", ind.last(l, 1))
    snap.put(prefix + "_open_1", ind.last(o, 1))
    snap.put(prefix + "_vol_sma10", ind.last(ind.sma(v, 10)))
    snap.put(prefix + "_vol_sma20", ind.last(ind.sma(v, 20)))
    snap.put(prefix + "_vol_partial", 1.0 if bars[-1].volume_partial else 0.0)
    if need_ema:
        e20, e50 = ind.ema(c, 20), ind.ema(c, 50)
        snap.put(prefix + "_ema20", ind.last(e20))
        snap.put(prefix + "_ema20_1", ind.last(e20, 1))
        snap.put(prefix + "_ema50", ind.last(e50))
    if need_atr:
        snap.put(prefix + "_atr14", ind.last(ind.atr(h, l, c, 14)))
    if need_st:
        line, _d = ind.supertrend(h, l, c, 7, 3.0)
        snap.put(prefix + "_supertrend_7_3", ind.last(line))
    # session VWAP over today's bars only
    today = [b for b in bars if b.start.date() == bars[-1].start.date()]
    if today:
        _o, th, tl, tc, tv = _series(today)
        snap.put(prefix + "_session_vwap", ind.last(ind.session_vwap(th, tl, tc, tv)))
    # coverage guards: [-1] fields need a complete previous bar; volume SMAs need complete windows
    if len(bars) >= 2 and not bars[-2].complete:
        for k in ("close_1", "high_1", "low_1", "open_1", "ema20_1"):
            snap.put("%s_%s" % (prefix, k), None, "INCOMPLETE_COVERAGE")
    for n, k in ((10, "vol_sma10"), (20, "vol_sma20")):
        if not all(b.complete for b in bars[-n:]):
            snap.put("%s_%s" % (prefix, k), None, "INCOMPLETE_COVERAGE")
    if today and not all(b.complete for b in today):
        snap.put(prefix + "_session_vwap", None, "INCOMPLETE_COVERAGE")


def build_snapshot(ib, as_of, daily_hist, quote=None, quote_missing_reason="MISSING") -> Snapshot:
    """ib: InstrumentBars; daily_hist: oldest-first completed daily dicts BEFORE today.
    quote: a quote whose last trade happened AT OR BEFORE as_of (the caller guarantees this), or None.
    Without it, quote-only fields (exchange ATP) are None with `quote_missing_reason`, and day OHLCV come from
    today's bars only when every minute since 09:15 is observed or proven no-trade."""
    as_of = to_ist(as_of)
    snap = Snapshot()
    _o, _c = session_bounds(as_of.date())
    snap.put("minutes_since_open", float(int((as_of - _o).total_seconds() // 60)))
    for f in UNAVAILABLE_FIELDS:
        snap.put(f, None, "UNAVAILABLE")

    m1, _ = ib.aggregate(1, as_of)
    m5, _ = ib.aggregate(5, as_of)
    _intraday(snap, "m1", m1, ib=ib, minutes=1, as_of=as_of)
    _intraday(snap, "m5", m5, need_atr=True, ib=ib, minutes=5, as_of=as_of)
    open_, _close = session_bounds(as_of.date())
    if as_of < open_ + timedelta(minutes=15):
        for k in ("open", "high", "low", "close", "vol", "close_1", "high_1", "low_1", "open_1", "vol_sma10",
                  "vol_sma20", "ema20", "ema20_1", "ema50", "atr14", "supertrend_7_3", "session_vwap"):
            snap.put("m15_" + k, None, "EARLY_SESSION")
    else:
        m15, _ = ib.aggregate(15, as_of)
        _intraday(snap, "m15", m15, need_ema=True, need_atr=True, need_st=True, ib=ib, minutes=15, as_of=as_of)
    # 1m session VWAP for EARLY MOMENTUM: bar-typical approximation (Chartink 1m VWAP formula not published)
    snap.put("m1_vwap", snap.get("m1_session_vwap"), snap.status.get("m1_session_vwap", "INSUFFICIENT"))

    # ---- daily (history + today's in-progress session) ----
    q = quote or {}
    ltp = q.get("ltp")
    if ltp is None and m1 and m1[-1].start.date() == as_of.date():
        ltp = m1[-1].close
    today_bars = [b for b in m1 if b.start.date() == as_of.date()]
    open_today, _ = session_bounds(as_of.date())
    elapsed = max(0, min(375, int((as_of - open_today).total_seconds() // 60)))
    bars_ok = bool(today_bars) and ib.coverage(open_today, elapsed)[2] == 0 if elapsed else False
    bar_reason = "MISSING" if not today_bars else "INCOMPLETE_COVERAGE"
    d_open = q.get("day_open") or (today_bars[0].open if bars_ok else None)
    d_high = q.get("day_high") or (max(b.high for b in today_bars) if bars_ok else None)
    d_low = q.get("day_low") or (min(b.low for b in today_bars) if bars_ok else None)
    d_vol = q.get("vtt") if q.get("vtt") is not None else (sum(b.volume for b in today_bars) if bars_ok else None)
    snap.put("ltp", ltp, "MISSING")
    snap.put("d_open", d_open, bar_reason)
    snap.put("d_high", d_high, bar_reason)
    snap.put("d_low", d_low, bar_reason)
    snap.put("d_close", ltp, "MISSING")
    snap.put("d_vol", float(d_vol) if d_vol is not None else None, "MISSING")
    snap.put("d_vwap", q.get("atp"), quote_missing_reason if not quote else "MISSING")  # exchange average traded price from Upstox full feed
    cp = q.get("cp") or (daily_hist[-1]["close"] if daily_hist else None)
    snap.put("prev_close", cp, "MISSING")
    rng = (d_high - d_low) if (d_high is not None and d_low is not None) else None
    snap.put("day_range_location", ((ltp - d_low) / rng) if (rng and ltp is not None) else None,
             "MISSING" if rng is None else "INSUFFICIENT")
    snap.put("pct_change", (100.0 * (ltp - cp) / cp) if (ltp is not None and cp) else None, "MISSING")
    snap.put("prev_day_high", daily_hist[-1]["high"] if daily_hist else None, "MISSING")
    snap.put("prev_day_low", daily_hist[-1]["low"] if daily_hist else None, "MISSING")

    hist = list(daily_hist)
    if None not in (d_open, d_high, d_low, ltp, d_vol):
        hist = hist + [{"date": as_of.date(), "open": d_open, "high": d_high, "low": d_low, "close": ltp,
                        "volume": d_vol}]
    if len(hist) >= 2:
        o = [x["open"] for x in hist]
        h = [x["high"] for x in hist]
        l = [x["low"] for x in hist]
        c = [x["close"] for x in hist]
        v = [float(x["volume"]) for x in hist]
        prior_v = [float(x["volume"]) for x in daily_hist]
        snap.put("d_vol_sma20", ind.last(ind.sma(prior_v, 20)))  # prior 20 completed sessions
        snap.put("d_vol_sma10", ind.last(ind.sma(prior_v, 10)))  # prior 10 completed sessions (native Top Loser, 2026-10-23)
        snap.put("d_avg_vol_20", ind.last(ind.sma(prior_v, 20)))
        snap.put("d_avg_vol_30", ind.last(ind.sma(prior_v, 30)))
        e20, e50 = ind.ema(c, 20), ind.ema(c, 50)
        snap.put("d_ema20", ind.last(e20))
        snap.put("d_ema50", ind.last(e50))
        snap.put("d_sma10", ind.last(ind.sma(c, 10)))
        snap.put("d_rsi14", ind.last(ind.rsi(c, 14)))
        snap.put("d_atr14", ind.last(ind.atr(h, l, c, 14)))
        snap.put("d_adx14", ind.last(ind.adx(h, l, c, 14)))
        ml, ms = ind.macd(c)
        snap.put("d_macd", ind.last(ml))
        snap.put("d_macd_signal", ind.last(ms))
        st10, _ = ind.supertrend(h, l, c, 10, 3.0)
        st7, _ = ind.supertrend(h, l, c, 7, 3.0)
        snap.put("d_supertrend_10_3", ind.last(st10))
        snap.put("d_supertrend_7_3", ind.last(st7))
        ad = ind.accdist(h, l, c, v)
        snap.put("d_accdist", ind.last(ad))
        snap.put("d_accdist_1", ind.last(ad, 1))
        if len(ad) >= 12:
            cnt = sum(1 for k in range(10) if ad[-1 - k] > ad[-3 - k])
            snap.put("d_accdist_up2_count10", float(cnt))
        else:
            snap.put("d_accdist_up2_count10", None)
        tail = hist[-250:]
        snap.put("w52_high", max(x["high"] for x in tail) if len(hist) >= 200 else None)
        snap.put("w52_low", min(x["low"] for x in tail) if len(hist) >= 200 else None)
        dv20 = snap.get("d_vol_sma20")
        snap.put("d_vol_ratio", (v[-1] / dv20) if dv20 else None)
        # weekly (completed weeks only for the "1/2 weeks ago" references)
        from .bars import resample_weekly
        weeks = resample_weekly(hist)
        cur_week = as_of.date().isocalendar()[:2]
        done_weeks = [w for w in weeks if w["week"] != tuple(cur_week)]
        if len(done_weeks) >= 12:
            wc = [w["close"] for w in done_weeks]
            wh = [w["high"] for w in done_weeks]
            wl = [w["low"] for w in done_weeks]
            wsma = ind.sma(wc, 10)
            wst, _ = ind.supertrend(wh, wl, wc, 10, 3.0)
            snap.put("w_close_1", wc[-1])
            snap.put("w_sma10_1", wsma[-1])
            snap.put("w_supertrend_1", wst[-1])
            snap.put("w_close_2", wc[-2])
            snap.put("w_sma10_2", wsma[-2])
            snap.put("w_supertrend_2", wst[-2])
        else:
            for k in ("w_close_1", "w_sma10_1", "w_supertrend_1", "w_close_2", "w_sma10_2", "w_supertrend_2"):
                snap.put(k, None)
    else:
        for k in ("d_vol_sma20", "d_vol_sma10", "d_ema20", "d_ema50", "d_sma10", "d_rsi14", "d_atr14", "d_adx14", "d_macd",
                  "d_supertrend_10_3", "d_supertrend_7_3", "d_accdist", "d_accdist_1", "d_accdist_up2_count10"):
            snap.put(k, None, "MISSING")
    return snap
