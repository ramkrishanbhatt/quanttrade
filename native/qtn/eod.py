"""Local EOD report (HTML + compact JSON) and deterministic pattern learning. No LLM calls.

Pattern learning covers winners, losers, flats, unresolved positions AND rejected/watchlist candidates, keyed by
exact primary-family combination, entry time bucket and side, always with denominators. Below 30 samples nothing
is called a pattern; rules are never changed by this module.
"""
from __future__ import annotations

import html
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .timeutil import IST, UTC

MIN_SAMPLE = 30
FLAT_BAND_PCT = 0.25   # |booked %| <= band is labelled FLAT; exact signs are reported alongside


def outcome(p):
    if not p.get("return_frozen"):
        return "UNRESOLVED"
    b = p.get("booked_pct") or 0.0
    return "WIN" if b > FLAT_BAND_PCT else "LOSS" if b < -FLAT_BAND_PCT else "FLAT"


def learn(ledger, session, strategy_ids=None):
    pos = ledger.positions(session)
    by = defaultdict(lambda: {"n": 0, "WIN": 0, "LOSS": 0, "FLAT": 0, "UNRESOLVED": 0, "booked_positive": 0,
                               "booked_negative": 0, "booked_zero": 0, "booked_pct": []})
    for p in pos:
        t = (p.get("entry_time") or "")[11:16]
        hb = t[:2] + (":00" if t[3:5] < "30" else ":30") if t else "?"
        k = (p["strategy"] + "@" + p.get("ruleset_hash", "?"), p["side"], "+".join(sorted(p.get("families") or [])), hb)
        g = by[k]
        g["n"] += 1
        g[outcome(p)] += 1
        if p.get("return_frozen"):
            b = p.get("booked_pct") or 0.0
            g["booked_pct"].append(b)
            g["booked_positive" if b > 0 else "booked_negative" if b < 0 else "booked_zero"] += 1
    rows = []
    for (strat, side, fams, hb), g in sorted(by.items()):
        b = g.pop("booked_pct")
        rows.append({"strategy": strat, "side": side, "families": fams, "entry_half_hour": hb, **g,
                     "mean_booked_pct": round(sum(b) / len(b), 4) if b else None,
                     "conclusion": "INSUFFICIENT SAMPLE (n<%d)" % MIN_SAMPLE if g["n"] < MIN_SAMPLE else "descriptive only"})
    funnel = defaultdict(lambda: defaultdict(int))
    sids = sorted({"%s@%s" % (p["strategy"], p["ruleset_hash"]) for p in pos if p.get("ruleset_hash")} | set(strategy_ids or []))
    for strat in sids:
        for f in ledger.funnel(strat, session):
            for r in json.loads(f["reasons_json"] or "[]") or [f["classification"]]:
                funnel[strat][r.split(":")[0]] += 1
    return {"session": session, "positions": len(pos), "groups": rows, "flat_band_pct": FLAT_BAND_PCT,
            "outcome_definition": "WIN > +%.2f%%, LOSS < -%.2f%%, FLAT within the band (gross booked %%); booked_positive/"
                                  "negative/zero are exact signs. UNRESOLVED = still open." % (FLAT_BAND_PCT, FLAT_BAND_PCT),
            "rejection_funnel": {k: dict(v) for k, v in funnel.items()},
            "limitations": ["Universe membership is the version used today (no point-in-time history: survivorship bias in multi-day studies).",
                            "Outcomes are simulated touches/quotes, not fills.",
                            "Below %d samples nothing is a pattern." % MIN_SAMPLE]}


def top_movers(desk, n=10):
    rows = []
    for m in desk.members:
        q = desk.quotes.get(m["instrument_key"])
        if q and q.get("ltp") is not None and q.get("cp"):
            rows.append({"symbol": m["symbol"], "pct": round(100 * (q["ltp"] / q["cp"] - 1), 2), "ltp": q["ltp"],
                         "asof": q["recv"].isoformat()})
    rows.sort(key=lambda r: r["pct"])
    return {"scope": "declared universe only (%d instruments) - not the whole NSE" % len(desk.members),
            "gainers": rows[::-1][:n], "losers": rows[:n]}


def data_coverage(desk):
    """Full-day coverage facts for the report; incomplete data is stated, never hidden."""
    # evaluated members only: the core plus extension members whose history is loaded
    evaluated = [m for m in desk.members if m.get("core", True) or m["instrument_key"] in getattr(desk, "warm", ())]
    members = len(evaluated)
    quoted = sum(1 for m in evaluated if m["instrument_key"] in desk.quotes)
    incomplete = sum(1 for _sym, (_B, snap) in desk.snapshots.items()
                     if getattr(snap, "status", {}).get("m5_close") == "INCOMPLETE_COVERAGE")
    unknown_min = 0
    if desk.last_boundary:
        from .timeutil import session_bounds
        open_, _ = session_bounds(desk.last_boundary.date())
        span = int((desk.last_boundary - open_).total_seconds() // 60)
        if span > 0:
            for m in evaluated:
                unknown_min += desk.bars[m["instrument_key"]].coverage(open_, span)[2]
    stale = [p["symbol"] for r in desk.runners for p in r.positions.values() if p.get("quote_stale")]
    pending = [p["symbol"] for r in desk.runners for p in r.positions.values() if p.get("paper_state") == "EXIT PENDING QUOTE"]
    w = []
    if quoted < members:
        w.append("%d of %d instruments never produced a quote" % (members - quoted, members))
    if incomplete:
        w.append("%d instruments ended with an incomplete latest 5m window (INCOMPLETE_COVERAGE)" % incomplete)
    if unknown_min:
        w.append("%d instrument-minutes were never observed and not proven no-trade" % unknown_min)
    if stale:
        w.append("positions valued on stale quotes: " + ", ".join(sorted(set(stale))))
    if pending:
        w.append("positions still EXIT PENDING QUOTE: " + ", ".join(sorted(set(pending))))
    if desk.last_boundary is None:
        w.append("Coverage UNKNOWN: no minute boundary has been evaluated this session (warm-up, restart backfill or "
                 "not connected); candle coverage and stops could not be checked")
    if desk.provider != "upstox":
        w.append("PROVIDER %s: not market data; excluded from cross-session learning" % desk.provider.upper())
    extension = sum(1 for m in desk.members if not m.get("core", True))
    if extension and members - sum(1 for m in desk.members if m.get("core", True)) < extension:
        w.append("liquidity extension: %d of %d members warm (others not evaluated)" % (
            members - sum(1 for m in desk.members if m.get("core", True)), extension))
    return {"members": members, "extension_members": extension, "quoted": quoted, "incomplete_latest_5m": incomplete,
            "unknown_instrument_minutes": unknown_min, "stale_positions": stale, "pending_exits": pending,
            "last_boundary": desk.last_boundary.isoformat() if desk.last_boundary else None, "warnings": w}


def report_state(desk, now, coverage):
    """INTRADAY PROVISIONAL before the session's close; after it FINAL only when the closing boundary was evaluated and
    no coverage warning exists, otherwise DATA INCOMPLETE. Strategy `status` COMPLETE means valuations only."""
    from .timeutil import session_bounds
    _open, close = session_bounds(desk.session)
    lb = desk.last_boundary
    if now < close:
        state = "INTRADAY PROVISIONAL"
    elif lb is None or lb < close or coverage.get("warnings"):
        state = "DATA INCOMPLETE"
    else:
        state = "FINAL"
    return {"state": state, "generated_ist": now.isoformat(timespec="seconds"),
            "last_completed_boundary": lb.isoformat() if lb else None,
            "live_since": desk.live_since.isoformat() if desk.live_since else None,
            "note": "Strategy 'status' COMPLETE = every position has a fresh valuation; it does not mean the session "
                    "or candle coverage is complete."}


def core_section_html(core_data):
    """Core paper EOD section (independent accounts, exit reasons, skipped boundaries, entry time slots)."""
    if not core_data:
        return ""
    e = lambda v: html.escape("—" if v is None else str(v))
    core_html = core_table_html(core_data, e)  # preserve reviewed TODAY/CUMULATIVE labels
    slots = [r for r in core_data.get("time_slots_all", []) if r.get("method") == "score"]
    if slots:
        core_html += ("<h3>Core entry time slots (score accounts, all sessions; descriptive only)</h3><p>%s</p><table><tr>"
                      "<th>Arm</th><th>Side</th><th>Slot (IST)</th><th>Trades</th><th>Sessions</th><th>Win %%</th>"
                      "<th>Mean net %%</th><th>Mean gross %%</th><th>Conclusion</th></tr>%s</table>") % (
            e(core_data.get("time_slot_note", "")), "".join(
                "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                    e(r["arm"]), e(r["side"]), e(r["slot"]), e(r["n"]), e(r["sessions"]), e(r["win_rate_pct"]),
                    e(r["mean_net_return_pct"]), e(r["mean_gross_return_pct"]), e(r["conclusion"])) for r in slots))
    return core_html


def build_eod(desk, out_dir: Path):
    session = str(desk.session)
    now = desk.clock()
    summaries = [r.summary(datetime.now(IST).isoformat(timespec="seconds")) for r in desk.runners]
    positions = [{k: v for k, v in p.items() if k not in ("entry_snapshot", "trailing_history", "plan")}
                 for r in desk.runners for p in r.positions.values()]
    learned = learn(desk.ledger, session, [r.sid for r in desk.runners])
    coverage = data_coverage(desk)
    state = report_state(desk, now, coverage)
    learned["report_state"] = state["state"]
    data = {"session": session, "generated_ist": state["generated_ist"], "report_state": state,
            "provider": desk.provider, "status": desk.status(), "summaries": summaries,
            "positions": positions, "pattern_learning": learned, "data_coverage": coverage, "top_movers": top_movers(desk),
            **quote_time_fields(desk),
            "governance": "Main and Shadow are separate ledgers; never pooled. No profitability claim. Gross P/L primary; modeled costs indicative.",
            "comparison": {s["strategy"]: {k: s[k] for k in ("overall_day_pct", "booked_contribution_pct", "positions",
                                                              "exited", "coverage_pct", "status")} for s in summaries}}
    core = getattr(desk, "core_paper", None)
    if core is not None:
        # Separate account evidence; never mixes Core positions into frozen Main/Shadow summaries.
        try:
            data["core_paper"] = core.book.research(now)
            from .core_report import add_time_slots
            add_time_slots(data["core_paper"], core.book.positions(), data["core_paper"]["session"])
        except Exception as exc:
            data["core_paper"] = {"status": "UNKNOWN", "error": type(exc).__name__ + ": " + str(exc)[:160]}
    liq_html = ""
    try:   # display/report only: modelled liquidity ceiling per instrument on today's cards (never summed)
        from .liquidity_capacity import snapshot as _liq_snapshot, eod_table
        cards = {}
        for p in positions:
            cards[p["symbol"]] = cards.get(p["symbol"], 0) + 1
        if core is not None:
            for p in core.book.positions():
                if p.get("symbol") and str(p.get("entry_session") or p.get("entry_time") or "")[:10] == session:
                    cards[p["symbol"]] = cards.get(p["symbol"], 0) + 1
        data["liquidity_capacity"], liq_html = eod_table(_liq_snapshot(desk, list(cards), now), cards)
    except Exception as exc:
        data["liquidity_capacity"] = {"status": "UNKNOWN", "error": type(exc).__name__}
    from .lab import save_patterns
    if desk.provider == "upstox":
        save_patterns(desk.ledger, session, learned)   # fixture/replay never enter the cross-session store
    out_dir.mkdir(parents=True, exist_ok=True)
    jp = out_dir / ("eod_%s.json" % session)
    jp.write_text(json.dumps(data, indent=1, default=str))
    (out_dir / "continuous_patterns.json").write_text(json.dumps(learned, indent=1, default=str))
    e = lambda v: html.escape("—" if v is None else str(v))
    rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        e(p["strategy"] + "@" + p.get("ruleset_hash", "?")[:8]), e(p["symbol"]), e(p["side"]), e(p["entry_time"][11:19]),
        e(p["entry_price"]), e((p.get("exit_time") or "")[11:19]), e(p.get("exit_price")),
        e(p.get("exit_reason") or p.get("paper_state")), e(outcome(p)),
        e(p.get("booked_pct") if p.get("return_frozen") else p.get("since_call_pct")),
        e(p.get("mfe_pct")), e(p.get("mae_pct")), e("yes" if p.get("profit_protection_reached") else "no")) for p in positions)
    cv = "".join("<li>%s</li>" % e(w) for w in coverage["warnings"]) or "<li>No coverage warnings recorded.</li>"
    sm = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        e(s["rules_version"]), e(s["total_entry_value"]), e(s["overall_day_pct"]), e(s["booked_contribution_pct"]),
        e(s["open_contribution_pct"]), e(s["positions"]), e(s["coverage_pct"]), e(s["status"])) for s in summaries)
    fn = "".join("<tr><td>%s</td><td>%s</td></tr>" % (e(k), e(json.dumps(v))) for k, v in learned["rejection_funnel"].items())
    tm = data["top_movers"]
    mv = "".join("<tr><td>%s</td><td>%s%%</td><td>%s</td><td>%s%%</td></tr>" % (
        e(g["symbol"]), e(g["pct"]), e(l["symbol"]), e(l["pct"])) for g, l in zip(tm["gainers"], tm["losers"]))
    page = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>QuantTrade Next EOD %(s)s</title><style>body{font:13px system-ui;background:#0b0f17;color:#dfe6f3;margin:16px}
table{border-collapse:collapse;width:100%%;margin:8px 0 18px}td,th{border:1px solid #1e2a3e;padding:4px 6px;text-align:left}
h1,h2{font-weight:700}small{color:#8593b0}.warn{color:#f5c46b}</style></head><body>
<h1>QuantTrade Next · EOD %(s)s · %(prov)s · %(state)s</h1>
<p><b>%(state)s</b> · generated %(gen)s IST · last completed boundary %(lb)s · live since %(ls)s</p><p class="warn">PAPER simulation only. Simulated touches/quotes, not fills. No profitability claim; Main and Shadow are separate ledgers.</p>
<h2>Strategy summaries</h2><table><tr><th>Ruleset</th><th>Entry value ₹</th><th>Day %%</th><th>Booked %%</th><th>Open %%</th><th>Positions</th><th>Coverage %%</th><th>Valuation status</th></tr>%(sm)s</table>
<p><small>Day %% = 100 x (booked + open P/L) / total entry value (quantity-weighted, gross, not account equity). %(snote)s</small></p>
<h2>Data coverage</h2><ul>%(cv)s</ul>
<h2>Paper positions (immutable entries/exits)</h2><table><tr><th>Strategy@config</th><th>Symbol</th><th>Side</th><th>Entry</th><th>Entry ₹</th><th>Exit</th><th>Exit ₹</th><th>Reason/state</th><th>Outcome</th><th>Booked/Open %%</th><th>MFE %%</th><th>MAE %%</th><th>Protection</th></tr>%(rows)s</table>
<h2>Rejection funnel (bucket evaluations)</h2><table>%(fn)s</table>
<h2>Top movers · %(scope)s</h2><table><tr><th>Gainer</th><th>%%</th><th>Loser</th><th>%%</th></tr>%(mv)s</table>
<p><small>JSON: eod_%(s)s.json · patterns: continuous_patterns.json · limitations: %(lim)s</small></p></body></html>""" % {
        "s": session, "prov": e(desk.provider), "sm": sm, "rows": rows, "cv": cv, "fn": fn, "mv": mv, "scope": e(tm["scope"]),
        "lim": e(" ".join(learned["limitations"])), "state": e(state["state"]), "gen": e(state["generated_ist"][11:19]),
        "lb": e((state["last_completed_boundary"] or "NONE")[11:16] or "NONE"), "ls": e((state["live_since"] or "NONE")[11:16] or "NONE"),
        "snote": e(state["note"])}
    core_html = core_section_html(data.get("core_paper"))
    if core_html:
        page = page.replace("</body>", core_html + "</body>")
    if liq_html:
        page = page.replace("</body>", liq_html + "</body>")
    hp = out_dir / ("eod_%s.html" % session)
    hp.write_text(page)
    return hp, jp


def quote_time_fields(desk):
    """REPORT-LABELS-V1. `first_observation` was always min() over each symbol's LATEST quote recv - i.e. the oldest
    latest quote, NOT the session's first observation. Value kept unchanged as a legacy alias; honest names added."""
    oldest = min((q["recv"] for q in desk.quotes.values()), default=None)
    live = getattr(desk, "live_since", None)
    return {"first_observation": oldest, "oldest_latest_quote_recv": oldest,
            "session_live_since": live.isoformat() if live else None,
            "first_observation_note": "legacy alias of oldest_latest_quote_recv (the oldest of each symbol's latest "
                                      "quote recv); not the session's first observation - see session_live_since"}


def core_table_html(core_data, e):
    """REPORT-LABELS-V1: booked net split into TODAY and CUMULATIVE columns (values unchanged; read from Core research)."""
    def today(a):
        v = a.get("booked_net_today")
        return "UNKNOWN" if v is None else v
    cr = "".join("<tr><td>%s / %s / %s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        e(a["arm"]), e(a["method"]), e(a["config_hash"][:8]), e(a.get("entries_today")), e(a.get("open")),
        e(a.get("open_notional")), e(today(a)), e(a.get("booked_net")), e(a.get("net_estimate")))
        for a in core_data.get("accounts", []))
    reasons = ", ".join("%s %s" % (e(k), e(v)) for k, v in sorted((core_data.get("exit_reasons_today") or {}).items())) or "none"
    return ("<h2>Core parallel paper experiment</h2><p>Independent virtual accounts; never pooled. Recorded per-account quantity policy, "
            "no capital cap. Fee estimates, uncalibrated ranking. %s</p><p>Exit reasons today: %s. Boundaries skipped "
            "(evidence too late): %s. Data alarms today: %s.</p><table><tr><th>Arm / method / version</th><th>Entries today</th>"
            "<th>Open</th><th>Open notional</th><th>Booked net TODAY</th><th>Booked net CUMULATIVE</th><th>Net estimate</th>"
            "</tr>%s</table>") % (
        e(core_data.get("status", core_data.get("parameters_status", "PROVISIONAL"))), reasons,
        e(core_data.get("boundaries_skipped", "UNKNOWN")), e(len(core_data.get("data_alarms_today") or [])), cr)
