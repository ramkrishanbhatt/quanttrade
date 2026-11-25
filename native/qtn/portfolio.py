"""Portfolio REVIEW adapter (Axis Direct holdings). Read-only snapshots; no order API of any kind.

No authenticated Axis Direct API is integrated, so the only supported source is a snapshot YOU export/save:
  data/portfolio/holdings_<YYYY-MM-DD>.csv  with header:  symbol,quantity,average_price[,isin]
The newest file is used; its date is shown, and unattended refresh is NOT available (disclosed in the UI).

Mapping to an instrument (stable identifier = Upstox instrument_key) uses only evidence:
  1. ISIN column, if present, matched against the Upstox NSE instrument file;
  2. exact NSE trading symbol match;
  3. a VERIFIED alias in data/portfolio/aliases.json:
       [{"broker_symbol": "...", "nse_symbol": "...", "isin": "...", "source": "...", "effective_date": "YYYY-MM-DD"}]
     an alias without source + effective_date + isin is ignored.
Anything else -> "NO ACTION — UNMAPPED BROKER SYMBOL". Holdings are never scanner evidence.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

UNMAPPED = "NO ACTION — UNMAPPED BROKER SYMBOL"


def latest_snapshot(folder: Path):
    files = sorted(folder.glob("holdings_*.csv"))
    return files[-1] if files else None


def load_aliases(folder: Path):
    p = folder / "aliases.json"
    if not p.exists():
        return {}, []
    try:
        rows = json.loads(p.read_text())
    except ValueError:
        return {}, ["aliases.json is not valid JSON; ignored"]
    ok, rejected = {}, []
    for a in rows if isinstance(rows, list) else []:
        if all(a.get(k) for k in ("broker_symbol", "nse_symbol", "isin", "source", "effective_date")):
            ok[a["broker_symbol"].strip().upper()] = a
        else:
            rejected.append("alias for %r ignored: needs nse_symbol, isin, source and effective_date" % a.get("broker_symbol"))
    return ok, rejected


def build_index(instruments):
    by_isin, by_sym = {}, {}
    for i in instruments or []:
        if i.get("segment") != "NSE_EQ":
            continue
        if i.get("isin"):
            by_isin.setdefault(i["isin"], i)
        if i.get("trading_symbol"):
            by_sym.setdefault(i["trading_symbol"].upper(), i)
    return by_isin, by_sym


def map_holdings(rows, instruments, aliases):
    by_isin, by_sym = build_index(instruments)
    out = []
    for r in rows:
        sym = (r.get("symbol") or "").strip().upper()
        isin = (r.get("isin") or "").strip().upper()
        try:
            qty = float(r.get("quantity") or "")
            avg = float(r.get("average_price") or "")
        except ValueError:
            out.append({"symbol": sym, "mapping": "INVALID ROW (quantity/average_price not numeric)", "action": UNMAPPED})
            continue
        ins, how = None, None
        if isin and isin in by_isin:
            ins, how = by_isin[isin], "ISIN %s" % isin
        elif sym in by_sym:
            ins, how = by_sym[sym], "exact NSE symbol"
        elif sym in aliases:
            a = aliases[sym]
            cand = by_isin.get(a["isin"].upper())
            if cand and cand.get("trading_symbol", "").upper() == a["nse_symbol"].upper():
                ins, how = cand, "verified alias (%s, effective %s)" % (a["source"], a["effective_date"])
        if ins is None:
            out.append({"symbol": sym, "quantity": qty, "average_price": avg, "instrument_key": None,
                        "mapping": "unmapped", "action": UNMAPPED})
        else:
            out.append({"symbol": ins["trading_symbol"], "broker_symbol": sym, "quantity": qty, "average_price": avg,
                        "instrument_key": ins["instrument_key"], "isin": ins.get("isin"), "mapping": how,
                        "action": "REVIEW (holding; not a scanner signal)"})
    return out


def read_snapshot(path: Path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return [{(k or "").strip().lower(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(fh)]


def portfolio_view(folder: Path, instruments, quotes):
    """Rows for the UI 'Declared Positions (Holdings)' panel, valued only with fresh current quotes."""
    snap = latest_snapshot(folder)
    if snap is None:
        return [], {"source": "none", "note": "No holdings snapshot. Save data/portfolio/holdings_<date>.csv (symbol,quantity,average_price[,isin]). Unattended Axis refresh is not available."}
    aliases, rejected = load_aliases(folder)
    rows = map_holdings(read_snapshot(snap), instruments, aliases)
    view = []
    invested = current = 0.0
    valued = 0
    for r in rows:
        q = quotes.get(r.get("instrument_key")) if r.get("instrument_key") else None
        ltp = q["ltp"] if q else None
        pnl = (ltp - r["average_price"]) * r["quantity"] if (ltp is not None and "average_price" in r) else None
        if pnl is not None:
            invested += r["average_price"] * r["quantity"]
            current += ltp * r["quantity"]
            valued += 1
        view.append({"symbol": r["symbol"], "quantity": r.get("quantity"), "average_price": r.get("average_price"),
                     "ltp": ltp, "overall_pnl": round(pnl, 2) if pnl is not None else None, "signal": r["action"],
                     "mapping": r["mapping"], "trade_date": snap.stem.replace("holdings_", "")})
    summary = {"source": "user snapshot %s (no unattended refresh)" % snap.name, "positions": len(rows), "valued": valued,
               "invested_value": round(invested, 2) if valued else None, "current_value": round(current, 2) if valued else None,
               "overall_pnl": round(current - invested, 2) if valued else None, "alias_warnings": rejected,
               "coverage": "%d/%d holdings valued with current quotes" % (valued, len(rows))}
    return view, summary
