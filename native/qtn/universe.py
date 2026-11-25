"""Tradable universe: Nifty 500 (default) ordinary NSE equities joined to Upstox instrument keys by ISIN.

Every build records a membership version (sha256 of the constituent file + date) and a list of mapping
exceptions (constituent without a matching NSE_EQ/EQ instrument, duplicates, series mismatches). Nothing is
silently dropped.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from .timeutil import IST

EXCLUDED_TYPES = {"ETF", "INDEX", "FUT", "CE", "PE", "RR", "RE", "MF", "GB", "GS", "SG", "TB", "DEBT"}
ORDINARY_SERIES = {"EQ", "BE", "BZ"}  # index files list EQ; BE/BZ appear for trade-to-trade constituents


def fetch_constituents(url: str) -> bytes:
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 (quanttrade-next research)", "Accept": "text/csv"})
    with urlopen(req, timeout=30) as r:
        return r.read()


def parse_constituents(raw: bytes):
    text = raw.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    out = []
    for r in rows:
        r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
        if not r.get("ISIN Code"):
            continue
        out.append({"company": r.get("Company Name"), "industry": r.get("Industry"), "symbol": r.get("Symbol"),
                    "series": r.get("Series"), "isin": r.get("ISIN Code")})
    return out


def build_universe(constituents_raw: bytes, instruments: list, index_name: str = "NIFTY500"):
    cons = parse_constituents(constituents_raw)
    by_isin = {}
    for ins in instruments:
        if ins.get("segment") != "NSE_EQ":
            continue
        by_isin.setdefault(ins.get("isin"), []).append(ins)
    members, exceptions = [], []
    seen = set()
    for c in cons:
        isin = c["isin"]
        if isin in seen:
            exceptions.append({"isin": isin, "symbol": c["symbol"], "reason": "duplicate constituent row"})
            continue
        seen.add(isin)
        cands = [i for i in by_isin.get(isin, []) if (i.get("instrument_type") or "").upper() not in EXCLUDED_TYPES]
        eq = [i for i in cands if (i.get("instrument_type") or "").upper() in ORDINARY_SERIES]
        if not eq:
            exceptions.append({"isin": isin, "symbol": c["symbol"],
                               "reason": "no NSE_EQ ordinary instrument for ISIN" if not cands
                               else "instrument_type not ordinary: %s" % sorted({i.get('instrument_type') for i in cands})})
            continue
        ins = sorted(eq, key=lambda i: (i.get("instrument_type") != "EQ", i.get("trading_symbol") != c["symbol"]))[0]
        if ins.get("trading_symbol") != c["symbol"]:
            exceptions.append({"isin": isin, "symbol": c["symbol"], "reason": "symbol differs; mapped by ISIN",
                               "upstox_symbol": ins.get("trading_symbol")})
        members.append({"symbol": ins.get("trading_symbol") or c["symbol"], "index_symbol": c["symbol"],
                        "isin": isin, "instrument_key": ins["instrument_key"], "industry": c["industry"],
                        "company": c["company"], "tick_size": ins.get("tick_size"), "lot_size": ins.get("lot_size"),
                        "instrument_type": ins.get("instrument_type")})
    version = {"index": index_name, "constituents_sha256": hashlib.sha256(constituents_raw).hexdigest(),
               "constituent_count": len(cons), "mapped_count": len(members), "exception_count": len(exceptions),
               "built_at_ist": datetime.now(IST).isoformat(timespec="seconds"),
               "note": "NSE constituent CSV carries no effective date; the sha256 + build time identify the version."}
    return {"version": version, "members": members, "exceptions": exceptions}


def save_universe(u: dict, data_dir: Path) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    tag = u["version"]["constituents_sha256"][:12]
    path = data_dir / ("universe_%s_%s.json" % (u["version"]["index"].lower(), tag))
    path.write_text(json.dumps(u, indent=1))
    (data_dir / "universe_current.json").write_text(json.dumps(u, indent=1))
    return path


def load_current(data_dir: Path):
    p = data_dir / "universe_current.json"
    return json.loads(p.read_text()) if p.exists() else None


# ---------------- liquidity extension (SHADOW_REGIME_AND_WIDE_CONTRACT.md) ----------------
BHAV_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"


def parse_bhavcopy(raw_zip: bytes):
    """NSE CM UDiFF bhavcopy (zip with one CSV) -> {ISIN: {symbol, series, close, turnover_inr, date}} for EQ series."""
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(raw_zip))
    rows = csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), encoding="utf-8"))
    out = {}
    for r in rows:
        if r.get("SctySrs") != "EQ" or not r.get("ISIN"):
            continue
        try:
            out[r["ISIN"]] = {"symbol": r["TckrSymb"], "close": float(r["ClsPric"]), "turnover_inr": float(r["TtlTrfVal"]),
                              "date": r["TradDt"]}
        except (KeyError, ValueError):
            continue
    return out


def fetch_bhavcopies(session_date, cache_dir: Path, sessions: int = 5, max_lookback_days: int = 14, fetch=None):
    """The last `sessions` NSE bhavcopies strictly before session_date (cached on disk; holidays simply 404).
    Returns [(yyyymmdd, raw_zip_bytes)] newest first."""
    from datetime import timedelta
    fetch = fetch or (lambda url: urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 (quanttrade-next research)"}),
                                          timeout=30).read())
    cache_dir.mkdir(parents=True, exist_ok=True)
    out, d = [], session_date
    for _ in range(max_lookback_days):
        d = d - timedelta(days=1)
        if d.weekday() >= 5:
            continue
        ymd = d.strftime("%Y%m%d")
        f = cache_dir / ("bhav_%s.zip" % ymd)
        if not f.exists():
            try:
                raw = fetch(BHAV_URL.format(ymd=ymd))
            except Exception:
                continue              # holiday (404) or archive unavailable: try the previous day
            if raw[:2] != b"PK":
                continue              # an HTML error page is not a bhavcopy
            f.write_bytes(raw)
        out.append((ymd, f.read_bytes()))
        if len(out) >= sessions:
            break
    return out


def build_liquid_extension(bhavs, instruments: list, core_isins: set, min_turnover_cr: float = 5.0,
                           min_price: float = 20.0, max_members: int = 1400):
    """Extra members = NSE EQ-series stocks NOT in the core universe whose MEDIAN daily turnover over the given
    bhavcopies is >= min_turnover_cr crore and whose latest close is >= min_price. A stock must trade in every file.
    Mapped to Upstox NSE_EQ instruments by ISIN; capped at max_members by turnover (subscription limit headroom)."""
    import statistics
    days = [parse_bhavcopy(raw) for _ymd, raw in bhavs]
    if not days:
        return {"version": {"index": "LIQUID_NSE_EXTENSION", "status": "UNAVAILABLE: no bhavcopy"}, "members": [], "exceptions": []}
    by_isin = {}
    for ins in instruments:
        if ins.get("segment") == "NSE_EQ" and (ins.get("instrument_type") or "").upper() == "EQ":
            by_isin.setdefault(ins.get("isin"), ins)
    picks, exceptions = [], []
    for isin, latest in days[0].items():
        if isin in core_isins or not all(isin in d for d in days):
            continue
        med = statistics.median(d[isin]["turnover_inr"] for d in days) / 1e7
        if med < min_turnover_cr or latest["close"] < min_price:
            continue
        ins = by_isin.get(isin)
        if not ins:
            exceptions.append({"isin": isin, "symbol": latest["symbol"], "reason": "no NSE_EQ EQ instrument for ISIN"})
            continue
        picks.append((med, {"symbol": ins.get("trading_symbol") or latest["symbol"], "index_symbol": latest["symbol"],
                            "isin": isin, "instrument_key": ins["instrument_key"], "industry": None, "company": ins.get("name"),
                            "tick_size": ins.get("tick_size"), "lot_size": ins.get("lot_size"), "instrument_type": "EQ",
                            "core": False, "median_turnover_cr": round(med, 2), "last_close": latest["close"]}))
    picks.sort(key=lambda x: -x[0])
    dropped = picks[max_members:]
    members = [m for _t, m in picks[:max_members]]
    raw_all = b"".join(raw for _y, raw in bhavs)
    version = {"index": "LIQUID_NSE_EXTENSION", "bhavcopy_dates": [y for y, _ in bhavs],
               "bhavcopy_sha256": hashlib.sha256(raw_all).hexdigest(), "min_median_turnover_cr": min_turnover_cr,
               "min_price": min_price, "series": "EQ", "mapped_count": len(members), "dropped_over_cap": len(dropped),
               "exception_count": len(exceptions), "built_at_ist": datetime.now(IST).isoformat(timespec="seconds"),
               "note": "Previous sessions' turnover only (no look-ahead into the trading day). Membership changes daily."}
    return {"version": version, "members": members, "exceptions": exceptions}
