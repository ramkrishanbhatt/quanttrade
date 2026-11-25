"""MODELLED WHOLE-SHARE LIQUIDITY CEILING, research display only (Astra spec 18 Nov 2026,
docs/research/2026-11-18/position_sizing/universal_liquidity_sizing/ALL_RULES_INTEGER_CAPACITY_SPEC.md).

One service for BOTH apps: Native cards call it in-process via /api/capacity, Chartink cards fetch the same endpoint
(CORS, like /api/candles). The arithmetic is qtn/capacity_reference.py, byte-identical to the reviewed reference.

What this is NOT:
- not a fill, order approval, executable maximum or sizing rule;
- never changes any recorded quantity, fill, P/L or ledger;
- cash and account-risk caps are deliberately EXCLUDED (owner direction 18 Nov).

Policy LIQCAP_V1_RESEARCH, explicit unvalidated parameters:
  participation p = 1 %, daily participation = 1 %, stress haircut h = 50 %  ->  0.5 % of the conservative reference.
  windows: intraday 1 x 5m entry + 1 x 5m liquidation; delivery/weekly 6 x 5m (30 min) entry + liquidation.

Inputs (all completed, all from data the desk already holds):
- 5m share volumes: desk InstrumentBars.aggregate(5, as_of) completed bars; bars with unknown missing minutes or
  partial volume are excluded. At least 20 valid bars are required, else UNKNOWN.
    entry window volume = N x min(median of last 20, last completed bar)
    exit window volume  = N x min(median of last 20, last completed bar, P25 of all valid bars held)
  The P25 term stands in for "thin periods an exit may need". It is not a time-of-day slot profile: that needs
  20 prior sessions of 5m bars and the desk keeps at most 5, so the slot profile is reported as NOT USED.
- daily share volumes: desk.daily (completed Upstox daily candles strictly before the session).
    daily reference = min(mean20, median20, nearest-rank P25 of the last 20 sessions); fewer than 20 -> UNKNOWN.
- lot: the universe member's lot_size and instrument_type (Upstox instrument master). Non-EQ or missing -> UNKNOWN.
Child slice: depth within a price budget, broker RMS limit, impact allowance, verified eligibility and a reconciled
shared allocation are NOT available, so the reference arithmetic always returns child_ceiling = None (UNKNOWN) and
remaining_ceiling = None. The exchange freeze quantity is reported for information only.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from statistics import median

from .capacity_reference import capacity as _arith
from .timeutil import to_ist

POLICY = {
    "id": "LIQCAP_V1_RESEARCH", "participation": "0.01", "daily_participation": "0.01", "stress": "0.5",
    "windows": {"intraday": {"entry_bars": 1, "exit_bars": 1, "minutes": 5},
                "delivery": {"entry_bars": 6, "exit_bars": 6, "minutes": 30}},
    "recent_bars": 20, "daily_sessions": 20, "slot_profile_sessions_required": 20,
    "cash": "EXCLUDED (owner direction 18 Nov 2026)",
    "label": "VOLUME PROXY · MODELLED WHOLE-SHARE LIQUIDITY CEILING · RESEARCH · NOT A FILL, ORDER APPROVAL OR SIZING RULE",
    "method": ("volume proxy: last-20-completed-5m-bar median capped by the last bar (exit also by held-bar P25); the 30-min "
               "window is six times that one-bar reference. This is not the 20-session time-of-day profile of the sizing "
               "spec (needs 20 prior sessions of 5m bars; the desk holds at most 5), so it is not the completed "
               "average-day execution-capacity model"),
}
MAX_SYMBOLS = 200
SUPPORTED_CLASSES = ("EQ",)   # explicit, verified instrument class only


def _vol(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0 else None


def p25(values):
    """Nearest-rank 25th percentile."""
    s = sorted(values)
    return s[max(1, math.ceil(0.25 * len(s))) - 1] if s else None


def window_volumes(m5_bars, as_of, policy=POLICY):
    """Entry/exit 5m-window volume references per horizon from completed 5m bars. Pure."""
    as_of = to_ist(as_of)
    valid = [b for b in (m5_bars or []) if b.end <= as_of and getattr(b, "complete", True)
             and not getattr(b, "volume_partial", False) and _vol(b.volume) is not None]
    excluded = len(m5_bars or []) - len(valid)
    need = policy["recent_bars"]
    prior_sessions = len({b.start.date() for b in valid if b.start.date() < as_of.date()})
    lineage = {"valid_5m_bars": len(valid), "excluded_5m_bars": excluded, "prior_sessions_held": prior_sessions,
               "slot_profile": "NOT USED: needs %d prior sessions of 5m bars; desk holds %d" % (
                   policy["slot_profile_sessions_required"], prior_sessions)}
    if len(valid) < need:
        return None, dict(lineage, reason="fewer than %d valid completed 5m bars (%d)" % (need, len(valid)))
    recent = [b.volume for b in valid[-need:]]
    med, last, q25 = median(recent), valid[-1].volume, p25([b.volume for b in valid])
    lineage.update(median20_5m=med, last_5m=last, p25_held_5m=q25, last_bar_end=valid[-1].end.isoformat())
    out = {}
    for h, w in policy["windows"].items():
        out[h] = {"entry": w["entry_bars"] * min(med, last), "exit": w["exit_bars"] * min(med, last, q25)}
    return out, lineage


def daily_reference(daily_rows, session, policy=POLICY):
    """min(mean20, median20, P25) of the last 20 completed sessions strictly before `session`. Pure."""
    rows = sorted([r for r in (daily_rows or []) if r.get("date") is not None and r["date"] < session],
                  key=lambda r: r["date"])
    n = policy["daily_sessions"]
    last = rows[-n:]
    if len(last) < n or len({r["date"] for r in last}) < n:
        return None, {"daily_sessions": len(last), "reason": "fewer than %d completed daily sessions (%d)" % (n, len(last))}
    vols = [_vol(r.get("volume")) for r in last]
    if any(v is None for v in vols):
        return None, {"daily_sessions": len(last), "reason": "invalid or missing daily volume in the last %d sessions" % n}
    mean = sum(vols) / n
    ref = min(mean, median(vols), p25(vols))
    return ref, {"daily_sessions": n, "mean20": mean, "median20": median(vols), "p25_20": p25(vols),
                 "first_session": last[0]["date"].isoformat(), "last_session": last[-1]["date"].isoformat()}


def instrument_capacity(member, m5_bars, daily_rows, as_of, session, policy=POLICY, freeze_quantity=None):
    """Both horizons for one instrument. Never raises on bad data; UNKNOWN carries a reason."""
    out = {"symbol": member.get("symbol"), "instrument_key": member.get("instrument_key"), "policy": policy["id"],
           "as_of": to_ist(as_of).isoformat(), "horizons": {}, "lot_size": None,
           "exchange_freeze_quantity": freeze_quantity,
           "freeze_note": "exchange per-order freeze (child-limit input only); broker RMS limit UNKNOWN"}
    lot, cls = member.get("lot_size"), member.get("instrument_type")
    # explicit supported class only (Astra R4): missing / None / non-EQ class, or a lot that is not a plain positive int
    # (bool is an int subclass), stays UNKNOWN; no EQ provenance is ever invented
    if cls not in SUPPORTED_CLASSES or type(lot) is not int or lot < 1:
        reason = "instrument class / lot size not verified (class %r, lot %r)" % (cls, lot)
        out["horizons"] = {h: {"status": "UNKNOWN", "reason": reason} for h in policy["windows"]}
        return out
    out.update(lot_size=lot, lot_source="universe member (Upstox instrument master), %s" % cls)
    try:
        wins, wl = window_volumes(m5_bars, as_of, policy)
        dref, dl = daily_reference(daily_rows, session, policy)
    except Exception as exc:   # display-only: never break a card
        out["horizons"] = {h: {"status": "UNKNOWN", "reason": "capacity error " + type(exc).__name__} for h in policy["windows"]}
        return out
    out["inputs"] = {"intraday_5m": wl, "daily": dl, "daily_reference": dref}
    for h, w in policy["windows"].items():
        reasons = [x.get("reason") for x in (wl, dl) if x.get("reason")]
        r = _arith(entry_volume=wins[h]["entry"] if wins else None, exit_volume=wins[h]["exit"] if wins else None,
                   daily_volume=dref, lot_size=lot, participation=policy["participation"],
                   daily_participation=policy["daily_participation"], stress=policy["stress"])
        r["window_minutes"] = w["minutes"]
        if wins:
            r["window_volumes"] = {"entry": wins[h]["entry"], "exit": wins[h]["exit"]}
        if reasons and r.get("liquidity_ceiling") is None:
            r["reason"] = "; ".join(reasons)
        out["horizons"][h] = r
    return out


_FREEZE = {}


def freeze_quantities(data_dir):
    """instrument_key -> exchange freeze quantity from the saved Upstox master (loaded once; missing file -> {})."""
    key = str(data_dir)
    if key not in _FREEZE:
        try:
            rows = json.loads((data_dir / "instruments_NSE.json").read_text())
            _FREEZE[key] = {r["instrument_key"]: r.get("freeze_quantity") for r in rows
                            if r.get("segment") == "NSE_EQ" and r.get("instrument_type") == "EQ"}
        except Exception:
            _FREEZE[key] = {}
    return _FREEZE[key]


def native_refs(desk, core=None, session=None):
    """symbol -> card references across ALL Native rules (calls today + open positions + Core open positions).
    Used only to state that the cards SHARE one instrument ceiling; never to multiply it."""
    refs = {}

    def add(sym, ref):
        if sym:
            refs.setdefault(sym, []).append(ref)
    for r in getattr(desk, "runners", []) or []:
        for c in list(getattr(r, "calls", {}).values()):
            add(c.get("symbol"), {"app": "native", "rule": r.version, "side": c.get("side"), "kind": "call"})
        for p in list(getattr(r, "positions", {}).values()):
            if not p.get("return_frozen"):
                add(p.get("symbol"), {"app": "native", "rule": r.version, "side": p.get("side"), "kind": "position"})
    if core is not None:
        try:
            for p in core.book.positions(active=True):
                add(p.get("symbol"), {"app": "native", "rule": "CORE " + str(p.get("account") or ""),
                                      "side": p.get("side"), "kind": "core position"})
        except Exception:
            pass
    return refs


FRESH_PHASES = ("LIVE", "FIXTURE", "REPLAY")    # effective Desk.status() states that may be shown as CURRENT
BAR_STALE_AFTER = timedelta(minutes=15)


def _phase(desk, now):
    """(phase, reason): a PURE request-time mirror of Desk.status()'s effective feed_state (qtn/desk.py), so the badge
    follows the app's own session/health contract (Astra R1 + round-2 F1). Desk.status() itself is never called: it
    writes desk.last_error on rollover. Phase names are Desk.status()'s. FIXTURE/REPLAY keep their own labels, as in
    Desk.status(), and are not clock-demoted."""
    from .desk import GRACE_S
    from .timeutil import session_bounds
    now = to_ist(now)
    st = getattr(desk, "feed_state", None)
    sess = getattr(desk, "session", None)
    if now.date() != sess:
        return "SESSION CLOSED", "session rollover: desk bound to %s, request %s" % (sess, now.date())
    if getattr(desk, "holiday", None):
        return "SESSION CLOSED", "SESSION CLOSED (holiday): last-known proxy, not live"
    if getattr(desk, "bootstrap_failed", None):
        return "BOOTSTRAP FAILED", "bootstrap failed"
    if st not in ("STREAMING", "LIVE"):
        return st, (None if st in FRESH_PHASES else "feed %s" % st)
    open_, close = session_bounds(now.date())
    limit = getattr(getattr(desk, "cfg", None), "stale_after_s", 90)
    newest = max((to_ist(q["recv"]) for q in list((getattr(desk, "quotes", None) or {}).values())
                  if q.get("recv") is not None), default=None)
    if now.weekday() >= 5:
        return "SESSION CLOSED", "SESSION CLOSED (weekend): last-known proxy, not live"
    if now > close:
        return "SESSION CLOSED", "SESSION CLOSED (after the %s close): last-known proxy, not live" % close.strftime("%H:%M")
    if now < open_ - timedelta(minutes=15):
        return "SESSION CLOSED", "SESSION CLOSED (before pre-open): last-known proxy, not live"
    if now < open_:
        return "PRE-OPEN", "PRE-OPEN: market not open yet"
    if newest is None or (now - newest).total_seconds() > limit:
        return "DATA STALE", "DATA STALE: no quote within %ss (feed disconnected or stalled)" % int(limit)
    if now < open_ + timedelta(minutes=5, seconds=GRACE_S):
        return "WAITING FOR FIRST BUCKET", "WAITING FOR FIRST BUCKET: first 5m bar not complete"
    if getattr(desk, "live_since", None) is None:
        return "WARMING UP", "WARMING UP: no live boundary evaluated yet"
    return "LIVE", None


def session_phase(desk, now):
    """Effective Desk.status() feed_state at `now`, without side effects."""
    return _phase(desk, now)[0]


def feed_freshness(desk, now):
    """(fresh, reason). CURRENT only in the LIVE phase (or a labelled FIXTURE/REPLAY desk); every other phase keeps the
    proxy as LAST-KNOWN with the phase as the reason."""
    ph, why = _phase(desk, now)
    return (True, None) if ph in FRESH_PHASES else (False, why or "feed %s" % ph)


def snapshot(desk, symbols, now, data_dir=None, core=None):
    """/api/capacity payload for up to MAX_SYMBOLS symbols. Read-only."""
    now = to_ist(now)
    syms = [s for s in dict.fromkeys(symbols or []) if s][:MAX_SYMBOLS]
    freeze = freeze_quantities(data_dir) if data_dir else {}
    refs = native_refs(desk, core)
    feed = getattr(desk, "feed_state", None)
    fresh, feed_why = feed_freshness(desk, now)
    rows, missing = {}, {}
    for s in syms:
        m = desk.by_symbol.get(s)
        if m is None:
            missing[s] = "not in the Native universe: no volume history held"
            continue
        k = m["instrument_key"]
        with desk.lock:
            ib = desk.bars.get(k)
            m5 = ib.aggregate(5, now)[0] if ib is not None else []
            daily = list(desk.daily.get(k, []))
        row = instrument_capacity(m, m5, daily, now, desk.session, freeze_quantity=freeze.get(k))
        last_end = ((row.get("inputs") or {}).get("intraday_5m") or {}).get("last_bar_end")
        why = feed_why
        if why is None and last_end is None:
            why = "no completed 5m bar"
        elif why is None and now - to_ist(datetime.fromisoformat(last_end)) > BAR_STALE_AFTER:
            why = "last completed bar ended %s (older than 15 min)" % last_end[11:16]
        row["stale"], row["stale_reason"] = why is not None, why
        # Sizing can distinguish unavailable volume history from an unhealthy feed. The display still stays UNKNOWN.
        row["feed_current"], row["volume_reference_missing"] = fresh, last_end is None
        row["native_refs"] = refs.get(s, [])
        rows[s] = row
    return {"policy": POLICY, "as_of": now.isoformat(), "feed_state": feed, "rows": rows, "not_available": missing,
            "shared_budget": "one ceiling per instrument, shared by every card and rule in both apps; never added up",
            "basis": "CURRENT volume-proxy estimate from completed bars; no entry-time estimate was recorded for any existing record"}


def eod_table(payload, cards):
    """EOD export rows + HTML: ONE row per instrument with the number of cards referencing it; never summed.
    `payload` is a /api/capacity response (or None when the service was unavailable); `cards` maps symbol -> count.
    Byte-identical in Chartink's liquidity_eod.py so both apps export the same contract."""
    import html as _h
    EXPORT_BASIS = "CURRENT VOLUME PROXY at report time; not entry-time sizing; not the 20-session time-of-day profile"
    rows_in = (payload or {}).get("rows") or {}
    na = (payload or {}).get("not_available") or {}
    out = []
    for sym in sorted(cards):
        r = rows_in.get(sym)
        if r is None:
            out.append({"symbol": sym, "cards": cards[sym], "intraday": None, "delivery": None,
                        "status": "UNKNOWN: " + (na.get(sym) or ("capacity service unavailable" if payload is None else "no row")),
                        "as_of": None, "basis": EXPORT_BASIS})
            continue
        hz = r.get("horizons") or {}
        cell = lambda h: (hz.get(h) or {}).get("liquidity_ceiling")
        why = "; ".join(sorted({(hz.get(h) or {}).get("reason") for h in ("intraday", "delivery") if (hz.get(h) or {}).get("reason")}))
        out.append({"symbol": sym, "cards": cards[sym], "intraday": cell("intraday"), "delivery": cell("delivery"),
                    "status": ("STALE" if r.get("stale") else "CURRENT") + (" · " + why if why else ""), "as_of": r.get("as_of"),
                    "basis": EXPORT_BASIS})
    e = lambda v: _h.escape("UNKNOWN" if v is None else str(v))
    trs = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        e(x["symbol"]), e(x["cards"]), e(x["intraday"]), e(x["delivery"]), e(x["status"]), e((x["as_of"] or "")[11:16] or None))
        for x in out) or "<tr><td colspan=\"6\">No instruments on today's cards.</td></tr>"
    page = ("<h2>Modelled whole-share liquidity ceiling (LIQCAP_V1_RESEARCH)</h2><p><small>Current volume proxy at report "
            "time from completed bars (last-20-bar method, not the 20-session time-of-day profile); not entry-time sizing, "
            "never used for historical P/L. One row per instrument: every card and "
            "rule referencing it shares ONE ceiling (never added up). Child slice UNKNOWN (no depth/broker limit/impact/"
            "eligibility). Cash excluded by owner. Research only: not a fill, order or sizing rule. Recorded quantities and "
            "booked P/L are unchanged.</small></p><table><tr><th>Symbol</th><th>Cards</th><th>Intraday 5-min ceiling</th>"
            "<th>Multi-day 30-min ceiling</th><th>Status</th><th>As of IST</th></tr>%s</table>") % trs
    return out, page
