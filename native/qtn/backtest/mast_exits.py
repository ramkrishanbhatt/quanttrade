"""MAST weekly-long exit study engine (preregistration rev 3.1, docs/research/2026-11-09/MAST_EXIT_RESEARCH_PROPOSAL.md).

RESEARCH ONLY. Pure functions over daily candle lists; no ledger, broker, network or production rule is touched.

Daily bar: {"date": "YYYY-MM-DD", "open", "high", "low", "close"}.  Decisions are taken on COMPLETED daily closes
and filled at the NEXT session's open.  Arms: C0 control, C1 ATR trail, C2 profit-activated swing low, C3 5% reference.
"""
import random
from qtn.indicators import atr as wilder_atr

ARMS = {
    "C0": {},
    "C1": {"atr_mult": 3.0},
    "C2": {"swing_k": 2, "arm_atr": 2.0},
    "C3": {"cat_pct": 5.0},
}
ROBUSTNESS = {"C1_2.5": ("C1", {"atr_mult": 2.5}), "C1_3.5": ("C1", {"atr_mult": 3.5}),
              "C2_k3": ("C2", {"swing_k": 3, "arm_atr": 2.0}), "C2_arm1.5": ("C2", {"swing_k": 2, "arm_atr": 1.5}),
              "C2_arm2.5": ("C2", {"swing_k": 2, "arm_atr": 2.5}), "C3_8": ("C3", {"cat_pct": 8.0})}
CAPITAL_INR = 10_000_000
UNIT_INR = 10_000


class FundingFail(Exception):
    def __init__(self, arm, date, shortfall):
        super().__init__("FUNDING_FAIL arm=%s date=%s shortfall=%.2f" % (arm, date, shortfall))
        self.arm, self.date, self.shortfall = arm, date, shortfall


class DoubleAdjustment(Exception):
    pass


# ------------------------------------------------------------------ costs (model of qtn.mast_core.delivery_costs)
def _br(v, cc):
    return min(cc["brokerage_per_order_inr"], v * cc["brokerage_pct_cap"] / 100)


def buy_side_cost(qty, entry, cc):
    v = qty * entry
    br, txn, sebi = _br(v, cc), v * cc["exchange_txn_pct"] / 100, v * cc["sebi_pct"] / 100
    return br + v * cc["stt_each_side_pct"] / 100 + txn + sebi + v * cc["stamp_buy_pct"] / 100 + \
        (br + txn + sebi) * cc["gst_pct"] / 100


def cost_pcts(entry, exit_, cc, model_notional, mult=1.0):
    """(entry_cost_pct, exit_cost_pct) of entry notional, computed at the cost model's notional (as mast_research)."""
    from qtn.mast_core import delivery_costs
    q = model_notional / entry
    tot = delivery_costs("long", q, entry, exit_, cc)["total"]
    buy = buy_side_cost(q, entry, cc)
    return mult * 100 * buy / model_notional, mult * 100 * (tot - buy) / model_notional


# ------------------------------------------------------------------ causal indicators
def atr_series(daily, n=14):
    """ATR at index t uses bars <= t only (Wilder)."""
    return wilder_atr([b["high"] for b in daily], [b["low"] for b in daily], [b["close"] for b in daily], n)


def atr_at_entry(daily, i0, n=14, series=None):
    """ATR14 over bars completed BEFORE the entry session i0 (the entry day's bar is never used)."""
    if i0 <= 0:
        return None
    a = atr_series(daily[:i0], n) if series is None else series
    return a[i0 - 1]


def confirmed_swing_lows(daily, k=2):
    """[(confirm_idx, bar_idx, low)]: bar j is a swing low if its low is below the k lows before AND after it;
    it becomes usable only once bar j+k has completed (confirm_idx = j+k)."""
    out = []
    lows = [b["low"] for b in daily]
    for j in range(k, len(daily) - k):
        if all(lows[j] < lows[j - m] for m in range(1, k + 1)) and all(lows[j] < lows[j + m] for m in range(1, k + 1)):
            out.append((j + k, j, lows[j]))
    return out


# ------------------------------------------------------------------ one trade, one arm
def simulate(daily, i0, c0_exit_i, last_i, arm, params=None, rt_cost_pct=0.0):
    """Replay one long from the open of session i0.

    c0_exit_i: session index whose OPEN is the control's exit (None if the control is still open at last_i).
    last_i:    final observation session (censoring); an open trade is marked at its close.
    Returns dict(exit_i, exit_price, reason, censored, highest_close, atr_entry, flags)."""
    p = dict(ARMS[arm] if arm in ARMS else {}, **(params or {}))
    entry = daily[i0]["open"]
    a = atr_series(daily) if arm in ("C1", "C2") else None
    a_entry = a[i0 - 1] if (a is not None and i0 > 0) else None
    swings = confirmed_swing_lows(daily, p.get("swing_k", 2)) if arm == "C2" else []
    flags = []
    if arm == "C2" and a_entry is None:
        flags.append("ATR_UNAVAILABLE")
    stop, armed, hc, pending = None, False, None, False
    for t in range(i0, last_i + 1):
        if c0_exit_i is not None and t == c0_exit_i:
            return _res(daily, t, "C0", False, hc, a_entry, flags)
        if pending:
            return _res(daily, t, arm, False, hc, a_entry, flags)
        c = daily[t]["close"]
        hc = c if hc is None else max(hc, c)
        if arm == "C1" and a[t] is not None:
            cand = hc - p["atr_mult"] * a[t]
            stop = cand if stop is None else max(stop, cand)
            pending = c < stop
        elif arm == "C2" and a_entry is not None:
            armed = armed or c >= entry + p["arm_atr"] * a_entry
            if armed:
                sw = [low for (ci, j, low) in swings if ci <= t and j >= i0]
                cand = max([entry * (1 + rt_cost_pct / 100)] + sw[-1:])
                stop = cand if stop is None else max(stop, cand)
                pending = c < stop
        elif arm == "C3":
            pending = c <= entry * (1 - p["cat_pct"] / 100)
    r = _res(daily, last_i, None, True, hc, a_entry, flags)
    return r


def _res(daily, i, reason, censored, hc, a_entry, flags):
    price = daily[i]["close"] if censored else daily[i]["open"]
    return {"exit_i": i, "exit_date": daily[i]["date"], "exit_price": price, "reason": reason or "CENSORED",
            "censored": censored, "highest_close": hc, "atr_entry": a_entry, "flags": list(flags)}


def trade_metrics(daily, i0, res, cc, notional=UNIT_INR, cost_mult=1.0):
    """PRIMARY costs use the account's actual Rs 10,000 quantity (fixed charges do not scale).
    Passing the legacy Rs 1,00,000 notional is a reconciliation DIAGNOSTIC only (amendment 1, M2)."""
    model_notional = notional
    e = daily[i0]["open"]
    x = res["exit_price"]
    ce, cx = cost_pcts(e, x, cc, model_notional, cost_mult)
    gross = 100 * (x / e - 1)
    net = gross - ce - (0.0 if res["censored"] else cx)
    hc = res["highest_close"] if res["highest_close"] is not None else e
    return {"gross_pct": gross, "net_pct": net, "entry_cost_pct": ce, "exit_cost_pct": 0.0 if res["censored"] else cx,
            "giveback_pct": 100 * max(0.0, hc - x) / e, "held_sessions": res["exit_i"] - i0}


# ------------------------------------------------------------------ corporate actions: one basis, no double adjustment
def classify_vendor_state(daily, ex_i, ratio, tol=0.03, normal_move=0.20, ref_raw_prev_close=None):
    """ratio = new shares per old share (1:5 split -> 5).  Raw data shows open/prev_close ~ 1/ratio at ex-date."""
    step = daily[ex_i]["open"] / daily[ex_i - 1]["close"]
    if abs(step * ratio - 1) <= tol:
        return "VENDOR_UNADJUSTED"
    if abs(step - 1) <= normal_move and ref_raw_prev_close is not None:
        ok = abs(daily[ex_i - 1]["close"] * ratio / ref_raw_prev_close - 1) <= tol
        return "VENDOR_ADJUSTED" if ok else "AMBIGUOUS"
    # continuity alone does not establish adjustment (amendment 1, M3): no evidence -> AMBIGUOUS
    return "AMBIGUOUS"


def apply_factor(daily, ex_i, ratio, state):
    """Divide pre-ex prices by ratio. Refuses unless the series was classified VENDOR_UNADJUSTED."""
    if state != "VENDOR_UNADJUSTED":
        raise DoubleAdjustment("refusing to adjust a series classified %s" % state)
    out = []
    for i, b in enumerate(daily):
        out.append(dict(b, **{k: b[k] / ratio for k in ("open", "high", "low", "close")}) if i < ex_i else dict(b))
    return out


def resolve_series(daily, ex_i, ratio, ref_raw_prev_close=None):
    """Return (series on one adjusted basis, vendor_state). AMBIGUOUS -> caller treats the trade as UNRESOLVED."""
    st = classify_vendor_state(daily, ex_i, ratio, ref_raw_prev_close=ref_raw_prev_close)
    if st == "VENDOR_ADJUSTED":
        return daily, st
    if st == "AMBIGUOUS":
        return daily, st
    adj = apply_factor(daily, ex_i, ratio, st)
    # post-check: no step may remain; the raw pre-ex close is the reference for the adjusted series
    if classify_vendor_state(adj, ex_i, ratio, ref_raw_prev_close=daily[ex_i - 1]["close"]) != "VENDOR_ADJUSTED":
        return daily, "AMBIGUOUS"
    return adj, st


# ------------------------------------------------------------------ account: identical capital, daily cash ledger
def account(arm, positions, calendar, capital=CAPITAL_INR, unit=UNIT_INR):
    """positions: dicts with entry_date, entry_price, entry_cost_pct, exit_date (None = censored), exit_price,
    exit_cost_pct, closes {date: close}.  Exits at the open are processed before same-day entries.
    Raises FundingFail if cash < 0 at any step.  Returns (equity list, daily rupee P/L list)."""
    by_entry, by_exit = {}, {}
    for k, p in enumerate(positions):
        by_entry.setdefault(p["entry_date"], []).append(k)
        if p.get("exit_date"):
            by_exit.setdefault(p["exit_date"], []).append(k)
    cash, open_, last, equity = float(capital), set(), {}, []
    for d in calendar:
        for k in by_exit.get(d, []):
            p = positions[k]
            q = unit / p["entry_price"]
            cash += q * p["exit_price"] - unit * p["exit_cost_pct"] / 100
            open_.discard(k)
        for k in by_entry.get(d, []):
            p = positions[k]
            cash -= unit + unit * p["entry_cost_pct"] / 100
            if p.get("exit_date") != d:
                open_.add(k)
            if cash < 0:
                raise FundingFail(arm, d, -cash)
        mtm = 0.0
        for k in open_:
            p = positions[k]
            c = p["closes"].get(d)
            if c is not None:
                last[k] = c
            mtm += unit / p["entry_price"] * last.get(k, p["entry_price"])
        equity.append(cash + mtm)
    pl = [equity[0] - capital] + [equity[i] - equity[i - 1] for i in range(1, len(equity))]
    return equity, pl


def max_drawdown_inr(pl, capital=CAPITAL_INR):
    eq, peak, dd = capital, capital, 0.0
    for x in pl:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return dd


# ------------------------------------------------------------------ uncertainty
def paired_dd_bootstrap(pl_control, pl_arm, capital=CAPITAL_INR, block=20, n=10000, seed=20261110):
    """Moving-block bootstrap of PAIRED daily rupee P/L; both equity curves rebuilt from the common capital.
    Returns list of relative drawdown improvements (dd_control - dd_arm) / dd_control per resample."""
    assert len(pl_control) == len(pl_arm)
    N, rng, out = len(pl_control), random.Random(seed), []
    starts = max(1, N - block + 1)
    for _ in range(n):
        idx = []
        while len(idx) < N:
            s = rng.randrange(starts)
            idx.extend(range(s, min(s + block, N)))
        idx = idx[:N]
        dc = max_drawdown_inr([pl_control[i] for i in idx], capital)
        da = max_drawdown_inr([pl_arm[i] for i in idx], capital)
        out.append((dc - da) / dc if dc > 0 else 0.0)
    return out


def week_cluster_bootstrap(deltas_by_week, n=10000, seed=20261110):
    """Trade-weighted mean paired delta, resampling entry weeks. Returns (mean, lo95, hi95, weeks_better, weeks)."""
    weeks = sorted(deltas_by_week)
    allv = [v for w in weeks for v in deltas_by_week[w]]
    mean = sum(allv) / len(allv)
    rng, means = random.Random(seed), []
    for _ in range(n):
        s = c = 0.0
        for _w in weeks:
            vs = deltas_by_week[weeks[rng.randrange(len(weeks))]]
            s += sum(vs)
            c += len(vs)
        means.append(s / c)
    means.sort()
    better = sum(1 for w in weeks if sum(deltas_by_week[w]) > 0)
    return mean, means[int(0.025 * n)], means[int(0.975 * n) - 1], better, len(weeks)


def holm(pvals):
    """{arm: p} -> {arm: Holm-adjusted p}."""
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m, out, run = len(items), {}, 0.0
    for r, (k, p) in enumerate(items):
        run = max(run, min(1.0, (m - r) * p))
        out[k] = run
    return out
