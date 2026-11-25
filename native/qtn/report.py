"""Builds the JSON contract consumed by the reused legacy desk UI (web/dashboard_v4.js).

The UI reads: session_date, rules_version, captured_at_utc, session_valid, bucket, watchlist, long_lifecycle,
short_lifecycle, history, portfolio, portfolio_summary, indices, market_regime, external_context, grouped_scoring,
plus (native additions) source_label, shadow_calls, feed_state. Nothing here invents market values.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .desk import BENCHMARKS, SECTOR_INDICES
from .registry import legacy_columns
from .timeutil import IST, UTC


def _breadth(desk):
    adv = dec = unch = 0
    core = [m for m in desk.members if m.get("core", True)]
    for m in core:                       # core (NIFTY 500) only, so the figure stays comparable across universes
        q = desk.quotes.get(m["instrument_key"])
        if not q or q.get("ltp") is None or not q.get("cp"):
            continue
        d = q["ltp"] - q["cp"]
        adv += d > 0
        dec += d < 0
        unch += d == 0
    return {"advances": adv, "declines": dec, "unchanged": unch, "scope": "declared universe (%d)" % len(core)}


def _indices(desk, now):
    out = []
    for key, name in BENCHMARKS.items():
        q = desk.index_quotes.get(key)
        if not q:
            out.append({"name": name, "ltp": None, "change": None, "source": "upstox", "asof": None, "stale": True})
            continue
        ch = 100 * (q["ltp"] / q["cp"] - 1) if q.get("cp") else None
        out.append({"name": name, "ltp": q["ltp"], "change": ch, "source": q.get("source", "upstox"),
                    "asof": q["recv"].astimezone(UTC).isoformat(), "stale": (now - q["recv"]).total_seconds() > desk.cfg.stale_after_s})
    return out


def _sectors(desk, now):
    """Sector % change vs previous close from Upstox NSE sector indices, highest first. Missing values are left out."""
    perf, newest, stale = [], None, False
    for key, name in SECTOR_INDICES.items():
        q = desk.index_quotes.get(key)
        try:
            ltp, cp = float(q["ltp"]), float(q["cp"])
            if not (ltp > 0 and cp > 0):
                continue
        except (TypeError, ValueError, KeyError):
            continue
        old = (now - q["recv"]).total_seconds() > desk.cfg.stale_after_s
        stale = stale or old
        newest = q["recv"] if newest is None or q["recv"] > newest else newest
        perf.append({"name": name, "ltp": ltp, "change": 100 * (ltp / cp - 1), "stale": old,
                     "asof": q["recv"].astimezone(UTC).isoformat()})
    if not perf:
        return {"available": False, "performance": [], "source": "Upstox NSE sector indices"}
    perf.sort(key=lambda x: (-x["change"], x["name"]))
    return {"available": True, "captured_at": newest.astimezone(UTC).isoformat(), "stale": stale, "performance": perf,
            "source": "Upstox NSE sector indices", "count": len(perf), "expected": len(SECTOR_INDICES)}


def _call_view(c, desk):
    v = dict(c)
    sym = c["symbol"]
    q = desk.quotes.get(c.get("instrument_key"))
    # Current LTP and session change always come from the SAME latest quote, for every row (watch, open, exited).
    # Entry/exit prices and booked return are separate frozen fields and are never overwritten here.
    if q and q.get("ltp") is not None:
        v["ltp"] = q["ltp"]
        v["ltp_time"] = q["recv"].isoformat(timespec="seconds")
        v["ltp_trade_time"] = q["ltt"].isoformat(timespec="seconds") if q.get("ltt") else None
        if c.get("return_frozen") and c.get("exit_signal_ltp"):
            s = 1 if c["side"] == "long" else -1
            v["after_exit_pct"] = 100 * s * (q["ltp"] / c["exit_signal_ltp"] - 1)
    if q and q.get("cp") and q.get("ltp") is not None:
        v["percent_change"] = 100 * (q["ltp"] / q["cp"] - 1)
    v.pop("buckets", None)
    if v.get("current_assessment"):
        v["current_assessment"] = {k: x for k, x in v["current_assessment"].items() if k != "traces"}
    if c.get("candidate_kind") != "CALL":
        v["lifecycle_status"] = "WATCH" if not c.get("return_frozen") else v.get("lifecycle_status")
    v["technical"] = {}
    v["dashboard_symbol"] = sym
    from .news import articles_for
    arts = articles_for(desk.ledger, c.get("instrument_key"), c.get("entry_time"))
    v["news"] = {"status": "SENTIMENT UNKNOWN · %d headline(s) · context only, never a rule input" % len(arts) if arts
                 else "No Upstox News API items stored (UNKNOWN)", "articles": arts}
    return v


def build_report(desk) -> dict:
    # Server thread: the evaluator and feed mutate calls/quotes under desk.lock, so read under it too
    # (unlocked iteration raised "dictionary changed size during iteration", 2026-10-21).
    with desk.lock:
        return _build_report(desk)


def _build_report(desk) -> dict:
    now = desk.clock()
    st = desk.status()
    newest = max((q["recv"] for q in desk.quotes.values()), default=None)
    main = next((r for r in desk.runners if r.role == "MAIN" and not r.monitor_only), None)
    shadow = [r for r in desk.runners if r is not main]
    calls = [_call_view(c, desk) for c in (main.calls.values() if main else [])]
    longs = [c for c in calls if c["side"] == "long"]
    shorts = [c for c in calls if c["side"] == "short"]
    shadow_calls = [_call_view(c, desk) for r in shadow for c in r.calls.values()]
    lb = desk.last_boundary
    bucket = None
    if lb:
        b5 = lb - timedelta(minutes=(lb.minute - 15) % 5) if lb.minute % 5 else lb
        bucket = b5.strftime("%H:%M IST (completed 5m bucket)")
    live = st["feed_state"] == "LIVE"
    pview, psum = holdings(desk)
    return {
        "session_date": str(desk.session), "rules_version": main.version if main else None,
        "captured_at_utc": (newest or now).astimezone(UTC).isoformat(timespec="seconds"),
        "session_valid": live, "feed_state": st["feed_state"], "provider": desk.provider,
        "source_label": {"upstox": "Upstox V3 feed", "fixture": "FIXTURE (test data, not market data)",
                         "replay": "REPLAY (historical)"}.get(desk.provider, desk.provider),
        "bucket": bucket, "watchlist": [], "long_lifecycle": longs, "short_lifecycle": shorts, "history": [],
        "shadow_calls": shadow_calls, "portfolio": pview, "portfolio_summary": psum,
        "indices": _indices(desk, now), "market_regime": "BREADTH %(advances)d▲ / %(declines)d▼ · %(scope)s" % _breadth(desk) if desk.quotes else "REGIME UNKNOWN",
        "external_context": {"market": {"available": any(k in desk.index_quotes for k in BENCHMARKS), "captured_at": newest.astimezone(UTC).isoformat() if newest else None,
                                        "stale": not live, "indices": [{"name": i["name"], "ltp": i["ltp"], "change": i["change"]} for i in _indices(desk, now)],
                                        "breadth": _breadth(desk)},
                             "sector": _sectors(desk, now), "news": {"available": False}, "broker": {}},
        "grouped_scoring": {},
        "live_broker_execution": False,
    }


_INSTR_CACHE = {}


def instruments(desk):
    p = desk.cfg.data_dir / "instruments_NSE.json"
    if not p.exists():
        return []
    m = p.stat().st_mtime
    if _INSTR_CACHE.get("m") != m:
        import json
        _INSTR_CACHE.update(m=m, rows=[r for r in json.loads(p.read_text()) if r.get("segment") == "NSE_EQ"])
    return _INSTR_CACHE["rows"]


def holdings(desk):
    from .portfolio import portfolio_view
    try:
        return portfolio_view(desk.cfg.data_dir / "portfolio", instruments(desk), {**desk.quotes, **desk.extra_quotes})
    except Exception as e:  # a bad snapshot must never break the desk
        return [], {"source": "error", "note": "holdings snapshot unreadable: %s" % e}


def columns_for(desk, symbol):
    with desk.lock:
        item = desk.snapshots.get(symbol)
    if not item:
        return {"columns": {}, "columns_time": None, "note": "no evaluated snapshot yet"}
    B, snap = item
    cols = legacy_columns(snap)
    cols["Symbol"] = symbol
    return {"columns": cols, "columns_time": B.astimezone(UTC).isoformat(), "basis": "completed bars at boundary; daily = live session"}


def simulations(desk):
    out = []
    for r in desk.runners:
        for p in r.positions.values():
            v = {k: x for k, x in p.items() if k not in ("entry_snapshot", "trailing_history", "plan")}
            v["trailing_history"] = p.get("trailing_history", [])[-10:]
            out.append(v)
    return out
