"""Chartink EOD export: modelled whole-share liquidity ceiling per instrument (LIQCAP_V1_RESEARCH, display only).

Fetches the SAME Native service the cards use (http://127.0.0.1:8788/api/capacity, read-only GET, short timeout). When
Native is not running, every row is UNKNOWN with that reason; nothing is guessed. eod_table() is byte-identical to
quanttrade_next/qtn/liquidity_capacity.py:eod_table so both apps export one contract. Cash excluded; not a fill.
"""
import json
from urllib.parse import quote
from urllib.request import urlopen

BASE = "http://127.0.0.1:8788"


def fetch(symbols, base=BASE, opener=urlopen, timeout=5):
    syms = sorted(set(s for s in symbols if s))
    rows, na, policy = {}, {}, None
    try:
        for i in range(0, len(syms), 200):
            with opener("%s/api/capacity?symbols=%s" % (base, quote(",".join(syms[i:i + 200]))), timeout=timeout) as r:
                d = json.load(r)
            rows.update(d.get("rows") or {}); na.update(d.get("not_available") or {}); policy = d.get("policy") or policy
    except Exception:
        return None
    return {"rows": rows, "not_available": na, "policy": policy}


def section(cards, **kw):
    """(rows, html) for the EOD report. `cards` maps symbol -> number of cards (calls + paper) referencing it."""
    return eod_table(fetch(list(cards), **kw), cards)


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
