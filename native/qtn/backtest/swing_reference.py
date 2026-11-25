# Frozen research-only dependency copied from untracked qtn/swing.py on 2026-11-03.
# Original SHA256: bd8e43a402b8e9ec8f176a9dc34edf82a298312a5d8d2e09a645f85e1ba5796b
# Does not load into live runners; retained to reproduce accounting defects.
"""Daily swing research engine (PAPER / BACKTEST ONLY). Stdlib only, Python 3.9+.

Implements rules/swing/swing_v0.json:
  universe (liquidity, history, corporate-action guard) -> relative-strength percentile -> trend filter ->
  setups (range/flag breakout with volume, pullback to EMA20 on contracting volume) -> risk plan (structure stop,
  1% risk sizing, caps) -> exits (stop, breakeven + chandelier trail after 1R, targets, time stop).

Timing contract (no look-ahead):
  * Everything decided at the close of day t uses bars 0..t only (indicators are causal; the volume average for the
    breakout test uses bars t-20..t-1, the base uses bars t-N..t-1).
  * Orders are filled at the OPEN of day t+1. The stop and R are recomputed from the actual fill price.
  * Stops/trails changed at a close apply from the next bar. A bar that touches stop and target is booked at the stop.
  * A gap through the stop fills at the open.
This module never places, modifies or cancels a broker order.
"""

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from qtn import indicators as ind


# ---------------------------------------------------------------- data
@dataclass
class Series:
    key: str
    symbol: str
    dates: List[str]
    o: List[float]
    h: List[float]
    l: List[float]
    c: List[float]
    v: List[float]
    idx: Dict[str, int] = field(default_factory=dict)
    ema_f: List[Optional[float]] = field(default_factory=list)
    ema_s: List[Optional[float]] = field(default_factory=list)
    atr: List[Optional[float]] = field(default_factory=list)
    vsma: List[Optional[float]] = field(default_factory=list)       # SMA of volume INCLUDING bar i
    turnover: List[float] = field(default_factory=list)
    ca_gap: List[bool] = field(default_factory=list)               # |open/prev close - 1| >= threshold at bar i


def series_from_upstox(key: str, symbol: str, candles: list, cfg: dict) -> Optional[Series]:
    """Upstox historical candles (newest-first [ts, o, h, l, c, v, oi]) -> oldest-first Series with indicators."""
    rows = sorted(((r[0][:10], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in candles
                   if r and r[1] and r[4]), key=lambda r: r[0])
    dedup = {}
    for r in rows:
        dedup[r[0]] = r
    rows = [dedup[d] for d in sorted(dedup)]
    if len(rows) < 30:
        return None
    s = Series(key, symbol, [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows],
               [r[3] for r in rows], [r[4] for r in rows], [r[5] for r in rows])
    s.idx = {d: i for i, d in enumerate(s.dates)}
    t = cfg["trend"]
    s.ema_f = ind.ema(s.c, t["ema_fast"])
    s.ema_s = ind.ema(s.c, t["ema_slow"])
    s.atr = ind.atr(s.h, s.l, s.c, cfg["risk"]["atr_period"])
    s.vsma = ind.sma(s.v, cfg["setups"]["breakout"]["volume_sma"])
    s.turnover = [c * v for c, v in zip(s.c, s.v)]
    g = cfg["universe"]["corporate_action_gap_abs"]
    s.ca_gap = [False] + [s.c[i - 1] > 0 and abs(s.o[i] / s.c[i - 1] - 1) >= g for i in range(1, len(s.c))]
    return s


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return None if n == 0 else (xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0)


# ---------------------------------------------------------------- universe / RS / trend
def liquidity_ok(s: Series, i: int, cfg: dict):
    """Returns (ok, reason). Uses bars i-w+1..i (all completed at the close of i)."""
    u = cfg["universe"]
    if i + 1 < u["min_history_bars"]:
        return False, "HISTORY_SHORT"
    if s.c[i] < u["min_price_inr"]:
        return False, "PRICE_BELOW_MIN"
    w = u["adv_window"]
    tv = s.turnover[i - w + 1:i + 1]
    if _median(tv) < u["min_median_turnover_inr"]:
        return False, "TURNOVER_BELOW_MIN"
    if sum(1 for x in tv if x >= u["min_turnover_day_inr"]) < u["min_days_above_day_turnover"]:
        return False, "TURNOVER_INCONSISTENT"
    lb = u["corporate_action_lookback_bars"]
    if any(s.ca_gap[max(0, i - lb + 1):i + 1]):
        return False, "CORPORATE_ACTION_SUSPECT"
    return True, None


def rs_raw(s: Series, i: int, cfg: dict) -> Optional[float]:
    tot = 0.0
    for n, wgt in cfg["relative_strength"]["weights"].items():
        n = int(n)
        if i - n < 0 or s.c[i - n] <= 0:
            return None
        tot += wgt * (s.c[i] / s.c[i - n] - 1.0)
    return tot


def percentile_ranks(values: Dict[str, float]) -> Dict[str, float]:
    """Percentile (0..100) of each key's value within the dict; ties share the average rank."""
    items = sorted(values.items(), key=lambda kv: kv[1])
    n = len(items)
    out, j = {}, 0
    while j < n:
        k = j
        while k + 1 < n and items[k + 1][1] == items[j][1]:
            k += 1
        pct = 100.0 * ((j + k) / 2.0) / (n - 1) if n > 1 else 100.0
        for m in range(j, k + 1):
            out[items[m][0]] = pct
        j = k + 1
    return out


def trend_ok(s: Series, i: int, cfg: dict) -> bool:
    t = cfg["trend"]
    f, sl = s.ema_f[i], s.ema_s[i]
    back = i - t["slow_rising_lookback"]
    if f is None or sl is None or back < 0 or s.ema_s[back] is None:
        return False
    return s.c[i] > f > sl and sl > s.ema_s[back]


# ---------------------------------------------------------------- setups
def breakout_signal(s: Series, i: int, cfg: dict) -> Optional[dict]:
    b = cfg["setups"]["breakout"]
    n = b["base_bars"]
    if not b.get("enabled", True) or i - n - b["flag_pole_lookback_bars"] < 0:
        return None
    base_h = max(s.h[i - n:i])
    base_l = min(s.l[i - n:i])
    if base_h <= 0 or 100.0 * (base_h - base_l) / base_h > b["max_base_depth_pct"]:
        return None
    if not s.c[i] > base_h:
        return None
    vavg = s.vsma[i - 1]                      # prior 20 bars, excludes the breakout day
    if not vavg or s.v[i] <= b["volume_multiple"] * vavg:
        return None
    rng = s.h[i] - s.l[i]
    if rng <= 0 or (s.h[i] - s.c[i]) > b["close_in_top_fraction_of_range"] * rng:
        return None
    a = s.atr[i]
    if not a or (s.c[i] - base_h) > b["max_close_above_base_atr"] * a:
        return None
    p0 = i - n - b["flag_pole_lookback_bars"]
    pole = 100.0 * (s.c[i - n - 1] / s.c[p0] - 1.0) if s.c[p0] > 0 else 0.0
    label = "FLAG" if pole >= b["flag_pole_min_gain_pct"] else "RANGE BREAKOUT"
    return {"setup": "BREAKOUT", "label": label, "structure_low": s.l[i], "atr": a, "signal_close": s.c[i],
            "base_high": base_h, "base_low": base_l, "volume_ratio": s.v[i] / vavg, "pole_pct": pole}


def pullback_signal(s: Series, i: int, cfg: dict) -> Optional[dict]:
    p = cfg["setups"]["pullback"]
    if not p.get("enabled", True) or i < 25:
        return None
    ef = s.ema_f
    tol = p["touch_tolerance_pct"] / 100.0
    touched = any(ef[j] and s.l[j] <= ef[j] * (1 + tol) for j in range(i - p["touch_window_bars"] + 1, i + 1))
    if not touched:
        return None
    if not (s.c[i] > s.o[i] and s.c[i] > s.h[i - 1] and s.c[i] > ef[i]):
        return None
    hi20 = max(s.h[i - 20:i])
    if hi20 <= 0 or 100.0 * (hi20 - min(s.l[i - p["touch_window_bars"] + 1:i + 1])) / hi20 > p["max_depth_from_20d_high_pct"]:
        return None
    k = p["contracting_volume_bars"]
    vavg = s.vsma[i - k - 1] if i - k - 1 >= 0 else None     # 20-bar average ending before the pullback bars
    if not vavg:
        return None
    pull_v = sum(s.v[i - k:i]) / k
    if pull_v > p["contracting_volume_max_ratio"] * vavg:
        return None
    a = s.atr[i]
    if not a:
        return None
    swing_low = min(s.l[i - cfg["risk"]["swing_low_bars"] + 1:i + 1])
    return {"setup": "PULLBACK", "label": "PULLBACK TO EMA20", "structure_low": swing_low, "atr": a,
            "signal_close": s.c[i], "pullback_volume_ratio": pull_v / vavg}


def signals_for(s: Series, i: int, cfg: dict) -> Optional[dict]:
    """Breakout takes precedence over pullback when both fire on the same bar."""
    return breakout_signal(s, i, cfg) or pullback_signal(s, i, cfg)


def plan_stop(sig: dict, entry: float, cfg: dict):
    """Final stop from the structure level, widened to >= min_stop_atr; None + reason when too wide."""
    r = cfg["risk"]
    a = sig["atr"]
    stop = sig["structure_low"] - r["stop_buffer_atr"] * a
    stop = min(stop, entry - r["min_stop_atr"] * a)
    dist = entry - stop
    if dist <= 0:
        return None, "STOP_NOT_BELOW_ENTRY"
    if dist > r["max_stop_atr"] * a:
        return None, "STOP_WIDER_THAN_MAX_ATR"
    if 100.0 * dist / entry > r["max_stop_pct"]:
        return None, "STOP_WIDER_THAN_MAX_PCT"
    return stop, None


def position_size(equity: float, entry: float, stop: float, adv_shares: float, cfg: dict) -> int:
    r = cfg["risk"]
    risk_inr = equity * r["risk_per_trade_pct"] / 100.0
    q = math.floor(risk_inr / (entry - stop))
    q = min(q, math.floor(equity * r["max_position_pct_of_equity"] / 100.0 / entry))
    if adv_shares:
        q = min(q, math.floor(adv_shares * r["max_qty_pct_of_adv"] / 100.0))
    return max(q, 0)


def costs(buy_notional: float, sell_notional: float, cfg: dict) -> float:
    k = cfg["costs"]
    brokerage = (k["brokerage_per_order_inr"] if buy_notional else 0) + (k["brokerage_per_order_inr"] if sell_notional else 0)
    stt = (buy_notional + sell_notional) * k["stt_pct_each_side"] / 100.0
    exch = (buy_notional + sell_notional) * k["exchange_txn_pct"] / 100.0
    sebi = (buy_notional + sell_notional) * k["sebi_pct"] / 100.0
    stamp = buy_notional * k["stamp_buy_pct"] / 100.0
    gst = (brokerage + exch + sebi) * k["gst_pct"] / 100.0
    dp = k["dp_charge_per_sell_inr"] if sell_notional else 0.0
    return brokerage + stt + exch + sebi + stamp + gst + dp


# ---------------------------------------------------------------- positions
@dataclass
class Position:
    key: str
    symbol: str
    setup: str
    label: str
    signal_date: str
    entry_date: str
    entry: float
    qty: int
    stop: float
    initial_stop: float
    r: float
    targets: list
    rs_pct: float
    bars_held: int = 0
    open_qty: int = 0
    highest_close: float = 0.0
    trail_armed: bool = False
    legs: list = field(default_factory=list)     # [date, qty, price, reason]
    cost_inr: float = 0.0
    mfe_r: float = 0.0
    mae_r: float = 0.0

    def __post_init__(self):
        self.open_qty = self.qty
        self.highest_close = self.entry


def _exit(pos: Position, date: str, qty: int, price: float, reason: str, cfg: dict):
    qty = min(qty, pos.open_qty)
    if qty <= 0:
        return
    pos.legs.append([date, qty, round(price, 4), reason])
    pos.open_qty -= qty
    pos.cost_inr += costs(0.0, qty * price, cfg)


def step_position(pos: Position, s: Series, i: int, cfg: dict, entered_today: bool = False):
    """Apply bar i to an open position: stops (gap-aware), targets, time stop. Then update trail at the close.
    entered_today: the position was filled at this bar's open, so only the part of the bar after the open counts,
    which daily data cannot separate; the bar's high/low are still used (conservatively: stop first)."""
    ex = cfg["exits"]
    d, o, h, l, c = s.dates[i], s.o[i], s.h[i], s.l[i], s.c[i]
    slip = ex["stop_slippage_pct"] / 100.0
    pos.mfe_r = max(pos.mfe_r, (h - pos.entry) / pos.r)
    pos.mae_r = min(pos.mae_r, (l - pos.entry) / pos.r)
    # 1) stop (gap first)
    if not entered_today and o <= pos.stop:
        _exit(pos, d, pos.open_qty, o * (1 - slip), "STOP GAP" if pos.stop < pos.entry or not pos.trail_armed else "TRAIL GAP", cfg)
        return
    if l <= pos.stop:
        reason = "STOP" if not pos.trail_armed else ("BREAKEVEN STOP" if abs(pos.stop - pos.entry) < 1e-9 else "TRAIL STOP")
        _exit(pos, d, pos.open_qty, pos.stop * (1 - slip), reason, cfg)
        return
    # 2) targets (only reached when the stop was not touched on this bar)
    for t in pos.targets:
        if t.get("done"):
            continue
        if h >= t["price"]:
            q = pos.open_qty if t["fraction"] >= 0.999 else max(1, round(pos.qty * t["fraction"]))
            fill = max(t["price"], o) if not entered_today else t["price"]     # gap above target fills at the open
            _exit(pos, d, q, fill, "TARGET %.1fR" % t["r"], cfg)
            t["done"] = True
    if pos.open_qty <= 0:
        return
    pos.bars_held += 1
    # 3) time stop at the close
    if pos.bars_held >= ex["time_stop_bars"]:
        _exit(pos, d, pos.open_qty, c, "TIME STOP %d BARS" % ex["time_stop_bars"], cfg)
        return
    # 4) end-of-bar stop management (applies from the next bar)
    pos.highest_close = max(pos.highest_close, c)
    if not pos.trail_armed and h >= pos.entry + ex["trail_after_r"] * pos.r:
        pos.trail_armed = True
    if pos.trail_armed:
        cand = [pos.stop]
        if h >= pos.entry + ex["breakeven_after_r"] * pos.r:
            cand.append(pos.entry)
        a = s.atr[i]
        if a:
            cand.append(pos.highest_close - ex["trail_atr_multiple"] * a)
        new = max(cand)
        if new < c:                      # never place a stop above the close it is set at
            pos.stop = max(pos.stop, new)


def summarize(pos: Position) -> dict:
    gross = sum(q * (p - pos.entry) for _, q, p, _ in pos.legs)
    exit_date = pos.legs[-1][0] if pos.legs else None
    notional = pos.qty * pos.entry
    return {"symbol": pos.symbol, "setup": pos.setup, "label": pos.label, "signal_date": pos.signal_date,
            "entry_date": pos.entry_date, "exit_date": exit_date, "entry": round(pos.entry, 4), "qty": pos.qty,
            "initial_stop": round(pos.initial_stop, 4), "r_per_share": round(pos.r, 4),
            "risk_pct": round(100 * pos.r / pos.entry, 3), "rs_pct": round(pos.rs_pct, 1),
            "legs": pos.legs, "exit_reason": pos.legs[-1][3] if pos.legs else None, "bars_held": pos.bars_held,
            "gross_inr": round(gross, 2), "costs_inr": round(pos.cost_inr, 2), "net_inr": round(gross - pos.cost_inr, 2),
            "net_r": round((gross - pos.cost_inr) / (pos.qty * pos.r), 4) if pos.qty else 0.0,
            "gross_pct": round(100 * gross / notional, 4) if notional else 0.0,
            "mfe_r": round(pos.mfe_r, 3), "mae_r": round(pos.mae_r, 3)}


# ---------------------------------------------------------------- portfolio backtest
class Backtest:
    def __init__(self, series: Dict[str, Series], cfg: dict, target_mode: str = None):
        self.S = series
        self.cfg = cfg
        mode = target_mode or cfg["exits"]["default_target_mode"]
        self.mode = mode
        self.target_spec = cfg["exits"]["target_modes"][mode]["targets"]
        self.calendar = sorted({d for s in series.values() for d in s.dates})

    def _targets(self, entry, r):
        return [{"r": tr, "fraction": fr, "price": entry + tr * r} for tr, fr in self.target_spec]

    def scan(self, date: str) -> List[dict]:
        """Signals at the close of `date` (all inputs <= date), ranked by RS percentile."""
        cfg = self.cfg
        elig, raw = {}, {}
        for k, s in self.S.items():
            i = s.idx.get(date)
            if i is None:
                continue
            ok, _ = liquidity_ok(s, i, cfg)
            if not ok:
                continue
            x = rs_raw(s, i, cfg)
            if x is None:
                continue
            elig[k] = i
            raw[k] = x
        pct = percentile_ranks(raw) if raw else {}
        out = []
        for k, i in elig.items():
            if pct[k] < cfg["relative_strength"]["min_percentile"]:
                continue
            s = self.S[k]
            if not trend_ok(s, i, cfg):
                continue
            sig = signals_for(s, i, cfg)
            if sig:
                sig.update({"key": k, "symbol": s.symbol, "date": date, "rs_pct": pct[k],
                            "adv_shares": _median(s.v[i - cfg["universe"]["adv_window"] + 1:i + 1])})
                out.append(sig)
        out.sort(key=lambda x: -x["rs_pct"])
        return out

    def run(self, start: str, end: str) -> dict:
        cfg, R = self.cfg, self.cfg["risk"]
        equity = float(R["starting_equity_inr"])
        cash = equity
        open_pos: List[Position] = []
        closed: List[dict] = []
        pending: List[dict] = []
        cooldown: Dict[str, str] = {}
        curve, skipped = [], {}
        days = [d for d in self.calendar if start <= d <= end]
        for d in days:
            # (1) fills for orders decided at the previous close
            filled_today = []
            slots = R["max_open_positions"] - len(open_pos)
            for sig in pending[:max(0, min(slots, R["max_new_entries_per_day"]))]:
                s = self.S[sig["key"]]
                i = s.idx.get(d)
                if i is None:
                    skipped["NO_BAR_NEXT_DAY"] = skipped.get("NO_BAR_NEXT_DAY", 0) + 1
                    continue
                if s.ca_gap[i]:
                    skipped["CORPORATE_ACTION_GAP_AT_ENTRY"] = skipped.get("CORPORATE_ACTION_GAP_AT_ENTRY", 0) + 1
                    continue
                o = s.o[i]
                if o > sig["signal_close"] * (1 + R["max_gap_up_entry_pct"] / 100.0):
                    skipped["GAP_UP_TOO_FAR"] = skipped.get("GAP_UP_TOO_FAR", 0) + 1
                    continue
                entry = o * (1 + cfg["costs"]["slippage_pct_each_side"] / 100.0)
                stop, why = plan_stop(sig, entry, cfg)
                if stop is None:
                    skipped[why] = skipped.get(why, 0) + 1
                    continue
                mtm = curve[-1][1] if curve else equity          # equity at the previous close (known before the open)
                planned = position_size(mtm, entry, stop, sig["adv_shares"], cfg)
                qty = min(planned, math.floor(cash / entry)) if entry > 0 else 0
                if planned > 0 and qty < R.get("min_fill_fraction_of_planned_risk", 0.0) * planned:
                    skipped["INSUFFICIENT_CASH"] = skipped.get("INSUFFICIENT_CASH", 0) + 1
                    continue
                if qty <= 0:
                    skipped["SIZE_ZERO_OR_NO_CASH"] = skipped.get("SIZE_ZERO_OR_NO_CASH", 0) + 1
                    continue
                pos = Position(sig["key"], sig["symbol"], sig["setup"], sig["label"], sig["date"], d, entry, qty,
                               stop, stop, entry - stop, self._targets(entry, entry - stop), sig["rs_pct"])
                pos.cost_inr += costs(qty * entry, 0.0, cfg)
                cash -= qty * entry
                open_pos.append(pos)
                filled_today.append(pos)
            pending = []
            # (2) manage open positions on bar d
            still = []
            for p in open_pos:
                s = self.S[p.key]
                i = s.idx.get(d)
                if i is None:
                    still.append(p)
                    continue
                if s.ca_gap[i] and p not in filled_today:
                    _exit(p, d, p.open_qty, s.c[i - 1], "CORPORATE ACTION SUSPECT (excluded)", cfg)
                else:
                    before = len(p.legs)
                    step_position(p, s, i, cfg, entered_today=p in filled_today)
                    for leg in p.legs[before:]:
                        cash += leg[1] * leg[2]
                if p.open_qty <= 0:
                    closed.append(summarize(p))
                    cooldown[p.key] = d
                else:
                    still.append(p)
            open_pos = still
            # (3) mark to market
            mtm = cash
            for p in open_pos:
                s = self.S[p.key]
                i = s.idx.get(d)
                px = s.c[i] if i is not None else p.entry
                mtm += p.open_qty * px
            curve.append((d, mtm))
            # (4) signals at the close for tomorrow's open
            held = {p.key for p in open_pos}
            cd = R["cooldown_bars_after_exit"]
            for sig in self.scan(d):
                if sig["key"] in held:
                    continue
                last_exit = cooldown.get(sig["key"])
                if last_exit and self.calendar.index(d) - self.calendar.index(last_exit) < cd:
                    continue
                pending.append(sig)
        # positions still open at the end are marked, not booked
        open_marks = []
        for p in open_pos:
            s = self.S[p.key]
            i = max(j for j, x in enumerate(s.dates) if x <= end)
            open_marks.append({"symbol": p.symbol, "entry_date": p.entry_date, "mark": s.c[i],
                               "open_r": round((s.c[i] - p.entry) / p.r, 3)})
        return {"mode": self.mode, "start": start, "end": end, "trades": closed, "open_at_end": open_marks,
                "equity_curve": curve, "skipped_entries": skipped, "starting_equity": equity}


def metrics(res: dict) -> dict:
    t = [x for x in res["trades"] if not str(x["exit_reason"]).startswith("CORPORATE ACTION")]
    curve = res["equity_curve"]
    n = len(t)
    if not curve:
        return {"trades": 0}
    peak, mdd = curve[0][1], 0.0
    for _, v in curve:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    wins = [x for x in t if x["net_inr"] > 0]
    losses = [x for x in t if x["net_inr"] <= 0]
    gp = sum(x["net_inr"] for x in wins)
    gl = -sum(x["net_inr"] for x in losses)
    reasons = {}
    for x in t:
        k = x["exit_reason"].split(" ")[0] if x["exit_reason"] else "?"
        k = {"TARGET": "TARGET", "TIME": "TIME STOP"}.get(k, x["exit_reason"])
        reasons[k] = reasons.get(k, 0) + 1
    by_setup = {}
    for x in t:
        b = by_setup.setdefault(x["label"], [0, 0.0])
        b[0] += 1
        b[1] += x["net_r"]
    return {"mode": res["mode"], "period": "%s..%s" % (res["start"], res["end"]), "trades": n,
            "win_rate_pct": round(100.0 * len(wins) / n, 1) if n else None,
            "avg_net_r": round(sum(x["net_r"] for x in t) / n, 3) if n else None,
            "profit_factor": round(gp / gl, 2) if gl > 0 else None,
            "total_return_pct": round(100.0 * (curve[-1][1] / res["starting_equity"] - 1), 2),
            "max_drawdown_pct": round(100.0 * mdd, 2),
            "avg_bars_held": round(sum(x["bars_held"] for x in t) / n, 1) if n else None,
            "exit_reasons": reasons, "by_setup": {k: {"n": v[0], "avg_net_r": round(v[1] / v[0], 3)} for k, v in by_setup.items()},
            "open_at_end": len(res["open_at_end"]), "skipped_entries": res["skipped_entries"]}
