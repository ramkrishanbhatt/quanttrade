"""Predefined setup-failure exit policies (paper/simulator CANDIDATES; none is active or validated).

A setup-failure exit is requested when the evidence that must stay true while HOLDING is confirmed false. It never
depends on profit, loss, R-multiples or the protective stop: a confirmed failure may exit a winner, a flat trade or
a loser. The emergency/protective stop, account loss stops, kill switch and session deadlines stay on independently
and can exit earlier; nothing here widens a stop.

Holding map (rules/challengers/tr60_exit_v2_1.json `confirmation`, `exit_policy.technical_invalidation`):
only price structure is a CONTINUOUS holding requirement. Entry triggers fading later (a Volume Blast bucket, a
fresh cross, confluence families, ranking) are normal after a breakout and are never exit evidence here.
UNKNOWN/stale inputs are a data alarm, never FALSE.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from .timeutil import IST

HOLDING_MAP = [
    {"condition": "STRUCTURE", "config": "confirmation.<side>.required[STRUCTURE]: ltp vs d_vwap; after 09:30 also "
                                         "ltp vs m15_session_vwap", "role": "CONTINUOUS",
     "use": "core holding requirement; evaluated on COMPLETED bars below, not on one LTP print"},
    {"condition": "PARTICIPATION", "config": "confirmation.<side>.required[PARTICIPATION]: bucket_volume_blast == 1",
     "role": "ENTRY_ONLY", "use": "the breakout volume surge normally fades; never exit evidence"},
    {"condition": "Confluence families / credit groups", "config": "families, confluence.min_distinct_credit_groups",
     "role": "ENTRY_ONLY", "use": "discovery events; never exit evidence"},
    {"condition": "MOMENTUM", "config": "confirmation.<side>.optional[MOMENTUM]: m5 body, ltp vs m1_open",
     "role": "ENTRY_TIMING", "use": "one-bar timing; flips on ordinary pullbacks, so not exit evidence"},
    {"condition": "RANGE_LOCATION", "config": "confirmation.<side>.optional[RANGE_LOCATION]: day_range_location",
     "role": "ENTRY_ONLY", "use": "moves as the range widens; not exit evidence"},
    {"condition": "TREND", "config": "confirmation.<side>.optional[TREND]: d_close vs d_ema20, m15_close vs m15_ema20",
     "role": "CONTEXT", "use": "slow context; reported, not used by the SF candidates"},
]

POLICIES = {
    "NONE": {"label": "No setup-failure exit (emergency stop, protection and session exits only)",
             "status": "BASELINE", "selectable": True},
    "TR60_TECHNICAL_INVALIDATION_V2_1": {
        "label": "Existing TR60 technical invalidation (reference)", "status": "EXISTING_PAPER_CHALLENGER",
        "selectable": False,
        "definition": "at each 5m boundary: STRUCTURE FAIL on the current LTP snapshot, or fewer than 2 of "
                      "MOMENTUM/RANGE_LOCATION/TREND can PASS (qtn/engine.py health_check)",
        "tradeoff": "fast; one LTP print below VWAP or a one-bar MOMENTUM flip can trigger it (pullback-prone)"},
    "SF_STRUCTURE_15M_V1": {
        "label": "Structure failure, completed 15m close (recommended candidate)", "status": "CANDIDATE_UNTESTED",
        "selectable": True, "timeframe": "15m", "persistence_bars": 1,
        "definition": "LONG fails at a completed 15m boundary when m15_close < m15_session_vwap AND a fresh quote "
                      "ltp < d_vwap. SHORT mirrors (> and >). Only bars that START at or after the entry fill count.",
        "tradeoff": "slower (decides at most every 15 min) but ignores intra-bar wicks and 5m chop"},
    "SF_STRUCTURE_5M_2BAR_V1": {
        "label": "Structure failure, two completed 5m closes (faster candidate)", "status": "CANDIDATE_UNTESTED",
        "selectable": True, "timeframe": "5m", "persistence_bars": 2,
        "definition": "LONG fails when the last TWO completed 5m closes are each < d_vwap at their bar end AND a "
                      "fresh quote ltp < d_vwap. SHORT mirrors. Only consecutive bars that START at or after the entry fill count.",
        "tradeoff": "reacts within ~10 min; more exits on pullbacks that later recover"},
}
RECOMMENDED = "SF_STRUCTURE_15M_V1"
VERSION = "exit_policies_v1.1 2026-11-12"
SIDES = ("long", "short")
SESSION_OPEN, SESSION_CLOSE = (9, 15), (15, 30)
MAX_CLOCK_SKEW_S = 1.0          # a quote stamped later than now + this is refused (future / clock skew)


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def _aware(t):
    return isinstance(t, datetime) and t.tzinfo is not None and t.utcoffset() is not None


def expected_bar_ends(entry_time, now, minutes):
    """Ends of completed `minutes` bars (aligned to 09:15 IST) that START at or after entry_time and END by now,
    same session only. The bar containing the entry fill is excluded (its close partly predates the position)."""
    n, e = now.astimezone(IST), entry_time.astimezone(IST)
    if n.date() != e.date():
        return []
    open_ = n.replace(hour=SESSION_OPEN[0], minute=SESSION_OPEN[1], second=0, microsecond=0)
    close = n.replace(hour=SESSION_CLOSE[0], minute=SESSION_CLOSE[1], second=0, microsecond=0)
    step, ends, end = timedelta(minutes=minutes), [], open_ + timedelta(minutes=minutes)
    while end <= min(n, close):
        if end - step >= e:
            ends.append(end)
        end += step
    return ends


def evaluate(policy_id, side, ev, max_quote_age_s):
    """Pure evaluation of ONE timestamped evidence object (built by a trusted adapter from final, completed bars):
      ev = {"now": aware datetime, "entry_time": aware datetime,
            "bars": [{"end": aware datetime, "close": float, "vwap": float}, ...]   oldest first, policy timeframe;
                    15m: vwap = m15_session_vwap at bar end; 5m: vwap = d_vwap at bar end,
            "quote": {"ltp": float, "d_vwap": float, "trade_time": aware datetime}}
    Returns {'status': INACTIVE|HEALTHY|UNKNOWN|INVALID, 'reason', 'policy', 'version', 'evidence'}.
    P/L, R and stops are not inputs by design. Malformed, old, non-consecutive, future or stale evidence is UNKNOWN
    (data alarm), never INVALID. `short` is evaluated for research only; the pilot controller is long-only."""
    meta = {}
    out = lambda st, why: {"status": st, "reason": why, "policy": policy_id, "version": VERSION, "evidence": meta}
    if policy_id == "NONE":
        return out("INACTIVE", "setup-failure exit off")
    pol = POLICIES.get(policy_id)
    if not pol or not pol.get("selectable"):
        return out("UNKNOWN", "policy %s is not selectable" % policy_id)
    if side not in SIDES:
        return out("UNKNOWN", "refused: side must be long or short")
    if not _num(max_quote_age_s):
        return out("UNKNOWN", "refused: max quote age must be a finite positive number")
    if not isinstance(ev, dict) or not _aware(ev.get("now")) or not _aware(ev.get("entry_time")):
        return out("UNKNOWN", "data alarm: evaluation time or entry time missing / not timezone-aware")
    now, minutes, need = ev["now"], int(pol["timeframe"][:-1]), pol["persistence_bars"]
    want = expected_bar_ends(ev["entry_time"], now, minutes)
    if len(want) < need:
        return out("INACTIVE", "waiting for %d completed %s bar(s) that start after entry" % (need, pol["timeframe"]))
    want = want[-need:]
    bars = ev.get("bars")
    if not isinstance(bars, list) or len(bars) < need or not all(isinstance(b, dict) for b in bars[-need:]):
        return out("UNKNOWN", "data alarm: completed %s bars unavailable" % pol["timeframe"])
    bars = bars[-need:]
    if [b.get("end") for b in bars] != want or not all(_aware(b["end"]) for b in bars):
        return out("UNKNOWN", "data alarm: bars are not the latest consecutive completed %s bars after entry"
                   % pol["timeframe"])
    if not all(_num(b.get("close")) and _num(b.get("vwap")) for b in bars):
        return out("UNKNOWN", "data alarm: bar close or VWAP missing / invalid")
    meta.update(evaluated_at=now.isoformat(), bar_ends=[b["end"].isoformat() for b in bars])
    s = 1 if side == "long" else -1
    below = (lambda a, b: a < b) if s == 1 else (lambda a, b: a > b)
    if not all(below(b["close"], b["vwap"]) for b in bars):
        return out("HEALTHY", "completed-bar structure intact")
    q = ev.get("quote")
    if not isinstance(q, dict) or not _aware(q.get("trade_time")) or not _num(q.get("ltp")) or not _num(q.get("d_vwap")):
        return out("UNKNOWN", "bar structure failed but no valid quote to confirm (data alarm)")
    qt = q["trade_time"]
    meta.update(quote_trade_time=qt.isoformat())
    if qt <= bars[-1]["end"]:
        return out("UNKNOWN", "bar structure failed but the quote is not after the bar end (data alarm)")
    if (qt - now).total_seconds() > MAX_CLOCK_SKEW_S:
        return out("UNKNOWN", "refused: quote time is in the future (clock skew / bad timestamp)")
    if (now - qt).total_seconds() > max_quote_age_s:
        return out("UNKNOWN", "bar structure failed but the quote is stale (data alarm)")
    if not below(q["ltp"], q["d_vwap"]):
        return out("HEALTHY", "bar closed through VWAP but price has reclaimed it (pullback, not failure)")
    return out("INVALID", "%s: completed %s structure failed and fresh LTP confirms" % (policy_id, pol["timeframe"]))
