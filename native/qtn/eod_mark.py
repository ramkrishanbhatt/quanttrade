"""EOD_MARK_V1 - end-of-session valuation marks for OPEN Core and MAST paper positions. Display/valuation only.

Why: NSE cash stocks with derivatives (closing auction session, qtn/session.py) stop continuous trading at 15:15; the
session close is the auction print in the 15:29 bar. A quote frozen at 15:14:59 is the last CONTINUOUS trade, not the
close, so after the session it must never be read as a fresh closing mark (23 Nov 2026: MARUTI recorded 14,071 vs
auction 14,010).

Sources (all read-only): the position's own recorded quote (ltp, last-trade time); the Native ledger's completed 1m
bars (candles_1m); the dated auction-eligibility snapshot frozen by qtn/session.py (data/session_eligibility/<date>.json).
Eligibility is never inferred from missing bars; an absent snapshot is UNKNOWN.

Mark sources (each mark carries policy, source, usable, price, mark_time, basis, eligibility, recorded_ltp/time, reason):
  AUCTION_1529  auction-eligible (or UNKNOWN eligibility with no 15:15-15:28 trade) and a traded print exists in the
                auction window 15:28-15:35 of the 3 Aug 2026 schedule (15:29 bar or a quote stamped in the window).
  LAST_TRADE    continuous-to-15:30 stock: its latest traded print of the valuation session (quote or 1m bar,
                whichever is later; an illiquid stock's last trade may be earlier in the session).
  STALE         a price exists but it is not the session close: auction-eligible with no auction print observed, no
                trade at all in the valuation session, or a schedule this policy does not verify (the CAS move to
                15:30-15:40 from 7 Dec 2026 is CAS_UNVERIFIED_SUBPHASE). Not usable for valuation; price is reference.
  UNKNOWN       no price at all.
Marks apply only once the valuation session has closed (>= 15:30 IST); in-session freshness is unchanged.

Never written anywhere: positions, ledgers, Core state, trading rules and the Core V1.1 identity (CORE_MODULES) are
untouched; overlays act on the API/view copies only. Outside CORE_MODULES by design."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from .session import CAS_RANDOM_CLOSURE, CASH_CLOSE, POST_CLOSE, cas_boundaries
from .timeutil import IST

POLICY = "EOD_MARK_V1"
AUCTION_1529 = "AUCTION_1529"
LAST_TRADE = "LAST_TRADE"
STALE = "STALE"
UNKNOWN = "UNKNOWN"
USABLE = (AUCTION_1529, LAST_TRADE)
STALE_QUOTE_WARNING = "quote stale"          # prefix of the Core card warning an EOD mark supersedes


def _ist(x):
    if x is None or x == "":
        return None
    if isinstance(x, datetime):
        d = x
    else:
        d = datetime.fromisoformat(str(x).replace(" ", "T"))
    return d.astimezone(IST) if d.tzinfo else d.replace(tzinfo=IST)


def _at(session: date, hm: str) -> datetime:
    h, m = map(int, hm.split(":"))
    return datetime(session.year, session.month, session.day, h, m, tzinfo=IST)


def _iso(d):
    return d.isoformat() if d else None


def session_closed(now, session: date) -> bool:
    n = _ist(now)
    return n.date() > session or (n.date() == session and n >= _at(session, CASH_CLOSE))


def valuation_session(times, now):
    """Most recent trading date seen in the recorded marks, never after `now` (no calendar needed: a weekend view
    values the last session that traded)."""
    n = _ist(now)
    ds = [d.date() for d in (_ist(x) for x in times) if d is not None and d.date() <= n.date()]
    return max(ds) if ds else None


def _auction_window(session: date):
    """(start, end) of the auction print window under the 3 Aug 2026 schedule; None for any other schedule."""
    b = dict((ph, hm) for hm, ph in (cas_boundaries(session) or []))
    if CAS_RANDOM_CLOSURE in b and POST_CLOSE in b:
        return _at(session, b[CAS_RANDOM_CLOSURE]), _at(session, b[POST_CLOSE])
    return None


def resolve(*, ltp, ltt, bars, eligible, session: date, now):
    """One position's EOD mark, or None while the valuation session is still open.

    bars: iterable of (start datetime, close, volume) 1m bars for this instrument (any dates; filtered here).
    eligible: True / False / None from the dated auction-eligibility snapshot."""
    if session is None or not session_closed(now, session):
        return None
    q_time = _ist(ltt)
    q_ok = ltp is not None and ltp > 0 and q_time is not None
    traded = sorted((_ist(s), float(c), v) for s, c, v in (bars or [])
                    if _ist(s) is not None and _ist(s).date() == session and v and v > 0 and c and c > 0)
    elig = "CAS" if eligible is True else "CONTINUOUS" if eligible is False else "UNKNOWN"
    base = {"policy": POLICY, "session": session.isoformat(), "eligibility": elig,
            "recorded_ltp": ltp if q_ok else None, "recorded_time": _iso(q_time)}

    def out(source, price, when, basis, reason):
        return dict(base, source=source, usable=source in USABLE, price=price, mark_time=_iso(when), basis=basis,
                    reason=reason)

    # Traded prints of the session as (order time, mark time, price, basis). A bar is ordered by its START (its trades
    # happened inside that minute), so a quote stamped at or after the bar start is the later, exact trade time.
    prints = [(s, min(s + timedelta(minutes=1), _at(session, CASH_CLOSE)), c, "1m bar") for s, c, _ in traded]
    if q_ok and q_time.date() == session:
        prints.append((q_time, q_time, float(ltp), "quote"))
    prints = [p[1:] for p in sorted(prints, key=lambda p: (p[0], p[3] == "quote"))]   # -> (mark time, price, basis)
    last = prints[-1] if prints else None

    if eligible is not False and cas_boundaries(session):
        window = _auction_window(session)
        if window is None:
            return out(STALE, float(ltp) if q_ok else (last[1] if last else None), last[0] if last else q_time,
                       last[2] if last else None,
                       "CAS schedule for %s is CAS_UNVERIFIED_SUBPHASE; %s does not resolve its auction print"
                       % (session.isoformat(), POLICY))
        lo, hi = window
        cont_end = _at(session, (cas_boundaries(session) or [(CASH_CLOSE, None)])[0][0])
        in_window = [p for p in prints if lo <= (p[0] - timedelta(minutes=1) if p[2] == "1m bar" else p[0]) < hi]
        after_cont = [s for s, _, _ in traded if cont_end <= s < lo]
        if in_window and (eligible is True or not after_cont):
            when, price, basis = in_window[-1]
            return out(AUCTION_1529, price, when, basis,
                       "closing-auction print %s; recorded %s at %s superseded" % (
                           when.strftime("%H:%M:%S"), ltp if q_ok else "no quote",
                           q_time.strftime("%H:%M:%S") if q_time else "-"))
        if eligible is True or not after_cont:
            ref = last or ((q_time, float(ltp), "quote") if q_ok else None)
            return out(STALE, ref[1] if ref else None, ref[0] if ref else None, ref[2] if ref else None,
                       "auction-eligible (%s): no closing-auction print observed 15:28-15:35; last trade %s is the last "
                       "continuous print, not the session close" % (elig, ref[0].strftime("%H:%M:%S") if ref else "none"))
        # UNKNOWN eligibility but trading continued after 15:15: continuous stock, fall through

    if last is not None:
        when, price, basis = last
        return out(LAST_TRADE, price, when, basis, "last traded print of the session at %s" % when.strftime("%H:%M:%S"))
    if q_ok:
        return out(STALE, float(ltp), q_time, "quote",
                   "no trade in valuation session %s; last price is from %s" % (session.isoformat(), q_time.date().isoformat()))
    return out(UNKNOWN, None, None, None, "no recorded price and no traded bar for session %s" % session.isoformat())


# ---------------------------------------------------------------- read-only sources

def frozen_eligibility(data_dir, session: date):
    """Callable (key, date) -> True/False/None from data/session_eligibility/<session>.json ONLY. Never builds or
    writes a snapshot (qtn/session.load_dated_eligibility does that inside the engine). Missing -> None."""
    f = Path(data_dir) / "session_eligibility" / ("%s.json" % session.isoformat())
    if not f.exists():
        return None
    try:
        doc = json.loads(f.read_text())
        as_of, keys = date.fromisoformat(doc["as_of"]), frozenset(doc["keys"])
    except (ValueError, KeyError, TypeError):
        return None
    return lambda key, d: (key in keys) if d == as_of else None


def read_bars(db_path, keys, session: date):
    """{key: [(start, close, volume), ...]} for the session's 15:00-15:35 window plus earlier traded bars, from the
    Native ledger opened read-only (mode=ro); a missing ledger returns {} and is never created."""
    p = Path(db_path)
    keys = sorted({k for k in keys if k})
    if not keys or not p.exists():
        return {}
    lo, hi = _at(session, "09:15").isoformat(), _at(session, "15:36").isoformat()
    con = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=5)
    try:
        out = {}
        for k in keys:
            rows = con.execute("SELECT start_ist, c, v FROM candles_1m WHERE instrument_key=? AND start_ist>=? AND "
                               "start_ist<? AND (v>0 OR start_ist>=?) ORDER BY start_ist",
                               (k, lo, hi, _at(session, "15:00").isoformat())).fetchall()
            if rows:
                out[k] = [(_ist(s), c, v) for s, c, v in rows]
        return out
    finally:
        con.close()


# ---------------------------------------------------------------- Core overlay (API copies only)

def _sgn(side):
    return -1 if side == "short" else 1


def core_marks(positions, *, now, eligibility, bars_for):
    """{position id: mark} for OPEN / EXIT_PENDING Core positions once their valuation session has closed.
    eligibility(key, date) -> True/False/None; bars_for(keys, date) -> {key: bars}. Positions are not modified."""
    live = [p for p in positions if p.get("state") in ("OPEN", "EXIT_PENDING")]
    session = valuation_session([p.get("quote_time") for p in live], now)
    if session is None or not session_closed(now, session):
        return {}
    bars = bars_for([p.get("instrument_key") for p in live], session) or {}
    out = {}
    for p in live:
        k = p.get("instrument_key")
        m = resolve(ltp=p.get("ltp"), ltt=p.get("quote_time"), bars=bars.get(k, []),
                    eligible=eligibility(k, session) if (eligibility and k) else None, session=session, now=now)
        if m is not None:
            out[p["id"]] = m
    return out


def overlay_cards(view, marks):
    """Attach marks to the /api/gems open cards (active/protection/unknown). A usable mark replaces the card's display
    LTP / P&L (original kept as ltp_recorded / pl_recorded) and supersedes its 'quote stale' warning; a STALE or
    UNKNOWN mark adds a warning instead. EXITED/history cards are never touched."""
    if not marks:
        return view
    for lst in ("active", "protection", "unknown"):
        for c in view.get(lst) or []:
            m = marks.get(c.get("lifecycle_id"))
            if m is None or c.get("state") == "EXITED":
                continue
            c["mark"] = m
            if m["usable"]:
                c["ltp_recorded"], c["ltp"] = c.get("ltp"), m["price"]
                c["valuation_time"] = m["mark_time"]
                if c.get("pl_kind", "UNREALISED") == "UNREALISED" and c.get("entry_price") and c.get("quantity"):
                    c["pl_recorded"] = c.get("pl")
                    c["pl"] = round(_sgn(c.get("side")) * (m["price"] - c["entry_price"]) * c["quantity"], 2)
                c["warnings"] = [w for w in (c.get("warnings") or []) if not str(w).startswith(STALE_QUOTE_WARNING)]
            else:
                c["warnings"] = list(c.get("warnings") or []) + ["EOD mark %s: %s" % (m["source"], m["reason"])]
    return view


def annotate_gems(view, positions, *, now, data_dir, ledger_path):
    """Server hook for /api/gems: returns {id: mark} for core_accounting.account_returns(eod_marks=...) and overlays the
    view's open cards. Read-only on every source."""
    def elig(key, d):
        f = elig.cache.setdefault(d, frozen_eligibility(data_dir, d))
        return f(key, d) if f else None
    elig.cache = {}
    marks = core_marks(positions, now=now, eligibility=elig,
                       bars_for=lambda keys, d: read_bars(ledger_path, keys, d))
    overlay_cards(view, marks)
    if marks:
        counts = {}
        for m in marks.values():
            counts[m["source"]] = counts.get(m["source"], 0) + 1
        view["eod_marks"] = {"policy": POLICY, "counts": counts, "session": next(iter(marks.values()))["session"]}
    return marks


# ---------------------------------------------------------------- MAST view overlay (web/mast_weekly_view.json copy)

def overlay_mast_view(view, *, now, key_of, eligibility, bars_for):
    """Attach an EOD mark to every non-EXITED MAST ledger row; a usable mark that differs from the recorded mark
    re-prices the row's display fields and the view's unrealised total (delta reported). The MAST ledger is never
    written."""
    led = view.get("ledger") or {}
    rows = [r for r in led.get("positions") or [] if r.get("state") != "EXITED"]
    session = valuation_session([r.get("last_mark_time") for r in rows], now)
    if not rows or session is None or not session_closed(now, session):
        return view
    keys = {r["symbol"]: key_of(r["symbol"]) for r in rows}
    bars = bars_for([k for k in keys.values() if k], session) or {}
    counts, delta = {}, 0.0
    for r in rows:
        k = keys.get(r["symbol"])
        m = resolve(ltp=r.get("ltp"), ltt=r.get("last_mark_time"), bars=bars.get(k, []) if k else [],
                    eligible=eligibility(k, session) if (eligibility and k) else None, session=session, now=now)
        if m is None:
            continue
        r["eod_mark"] = m
        counts[m["source"]] = counts.get(m["source"], 0) + 1
        old = r.get("ltp")
        if m["usable"] and old and m["price"] != old and r.get("entry_price") and r.get("quantity"):
            s, e, q, new = _sgn(r.get("side")), r["entry_price"], r["quantity"], m["price"]
            r["ltp_recorded"], r["ltp"] = old, new
            upl = round(s * (new - e) * q, 2)
            delta += upl - (r.get("unrealised_pnl") or 0)
            r["unrealised_pnl"] = upl
            r["since_entry_pct"] = round(100 * s * (new / e - 1), 4)
            if r.get("daily_mtm_pct") is not None:
                prev = old / (1 + s * r["daily_mtm_pct"] / 100)
                r["daily_mtm_pct"] = round(100 * s * (new / prev - 1), 4)
    if counts:
        if delta and isinstance(led.get("unrealised_pnl"), (int, float)):
            led["unrealised_pnl"] = round(led["unrealised_pnl"] + delta, 2)
        led["eod_marks"] = {"policy": POLICY, "session": session.isoformat(), "counts": counts,
                            "adjustment_inr": round(delta, 2),
                            "note": "display/valuation overlay; MAST ledger marks are unchanged"}
    return view
