#!/usr/bin/env python3
"""INDEX-BACKFILL-V1 (25 Nov 2026): historical 1m + daily candles for broad-market NSE indices, for LEARN_V1_1.

  python3 tools/index_backfill.py [--data-dir D] [--offline] [--keys K ...] [--with-sectors]

For every session in the paper ledger (DISTINCT positions.session_date, plus Core entry sessions) it fetches the
Upstox historical-candle REST API (/v3/historical-candle, the app's own UpstoxClient and RateLimiter) for NIFTY 50,
BANK NIFTY, NIFTY 500, NIFTY MIDCAP 100, NIFTY SMALLCAP 100 and INDIA VIX, and stores them in a SEPARATE file:

  data/index_bars/index_bars.sqlite3     index_bars_1m, index_bars_day, backfill_runs
  data/index_bars/cache/<key>/<unit>_<YYYY-MM>_<to>.json    raw API responses (one calendar month per request)

Safety
  * Read-only for trading data: the ledger and Core DB are opened with mode=ro; nothing is written to them.
  * Idempotent: INSERT OR REPLACE by (instrument_key, start_ist); a complete past month is served from the cache.
  * --offline never touches the network: it loads the newest cached response per month; a month with no cache is
    reported under `missing` and NOT filled (never a guess).
  * Tokens are never printed: error text is redacted before it is printed or written.
  * The historical API is only asked for days before today. Today's session (after 15:30 IST) comes from the
    intraday endpoint (source 'upstox_intraday', never cached) and is listed under incomplete_sessions until it has
    375 bars for every key.
"""
from __future__ import annotations

import argparse
import calendar
import json
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qtn.timeutil import IST, parse_ts  # noqa: E402

POLICY = "INDEX_BACKFILL_V1"
DEFAULT_KEYS = ("NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank", "NSE_INDEX|Nifty 500", "NSE_INDEX|NIFTY MIDCAP 100",
                "NSE_INDEX|NIFTY SMLCAP 100", "NSE_INDEX|India VIX")
SESSION_MINUTES = 375
SCHEMA = """
CREATE TABLE IF NOT EXISTS index_bars_1m(instrument_key TEXT, start_ist TEXT, o REAL, h REAL, l REAL, c REAL, v INT,
  oi INT, source TEXT, PRIMARY KEY(instrument_key, start_ist)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS index_bars_day(instrument_key TEXT, start_ist TEXT, o REAL, h REAL, l REAL, c REAL, v INT,
  oi INT, source TEXT, PRIMARY KEY(instrument_key, start_ist)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS backfill_runs(run_utc TEXT, policy TEXT, mode TEXT, report_json TEXT);
"""


def _ro(path):
    return sqlite3.connect("file:%s?mode=ro" % Path(path), uri=True, timeout=10)


def ledger_sessions(data_dir):
    """Every session with a paper position (any state) in the ledger, plus Core entry sessions. Read-only."""
    out = set()
    led = Path(data_dir) / "quanttrade_next.sqlite3"
    if led.exists():
        con = _ro(led)
        try:
            out |= {r[0] for r in con.execute("SELECT DISTINCT session_date FROM positions") if r[0]}
        finally:
            con.close()
    core = Path(data_dir) / "core" / "core_paper.sqlite3"
    if core.exists():
        con = _ro(core)
        try:
            for (pj,) in con.execute("SELECT payload FROM core_positions"):
                try:
                    s = json.loads(pj).get("entry_session")
                except ValueError:
                    continue
                if s:
                    out.add(s)
        except sqlite3.Error:
            pass
        finally:
            con.close()
    return sorted(s for s in out if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(s)))


def month_windows(sessions, today):
    """[(YYYY-MM, from, to, complete)] calendar-month windows (<= 31 days, the 1m API limit) for sessions < today."""
    months = sorted({s[:7] for s in sessions if s < today.isoformat()})
    out = []
    for ym in months:
        y, m = int(ym[:4]), int(ym[5:])
        first = date(y, m, 1)
        last = date(y, m, calendar.monthrange(y, m)[1])
        to = min(last, today - timedelta(days=1))
        out.append((ym, first.isoformat(), to.isoformat(), to == last))
    return out


def _slug(key):
    return re.sub(r"[^A-Za-z0-9]+", "_", key).strip("_")


class Redactor:
    PAT = re.compile(r"(?i)(bearer\s+|access_token[\"'=: ]+|token[\"'=: ]+)([^\s\"',}]+)")

    def __init__(self, secrets=()):
        self.secrets = [s for s in secrets if s]

    def __call__(self, text):
        text = str(text)
        for s in self.secrets:
            text = text.replace(s, "[redacted]")
        return self.PAT.sub(lambda m: m.group(1) + "[redacted]", text)[:300]


def _cached(cache_dir, key, unit, ym):
    d = Path(cache_dir) / _slug(key)
    files = sorted(d.glob("%s_%s_*.json" % (unit, ym)))
    return files[-1] if files else None


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj))
    tmp.replace(path)


def _rows(key, candles, source, keep_days=None):
    out = []
    for c in candles or []:
        try:
            t = parse_ts(c[0])
        except (ValueError, TypeError, IndexError):
            continue
        if keep_days is not None and t.date().isoformat() not in keep_days:
            continue
        v = int(c[5]) if len(c) > 5 and c[5] is not None else 0
        oi = int(c[6]) if len(c) > 6 and c[6] is not None else 0
        out.append((key, t.isoformat(), c[1], c[2], c[3], c[4], v, oi, source))
    return out


def run(data_dir=None, client=None, now=None, offline=False, keys=None, out_db=None):
    if data_dir is None:
        from qtn.config import Config
        data_dir = Config().data_dir
    data_dir = Path(data_dir)
    now = (now or datetime.now(IST)).astimezone(IST)
    today = now.date()
    keys = list(keys or DEFAULT_KEYS)
    root = data_dir / "index_bars"
    cache = root / "cache"
    db_path = Path(out_db) if out_db else root / "index_bars.sqlite3"
    sessions = ledger_sessions(data_dir)
    keep = set(sessions)
    rep = {"policy": POLICY, "mode": "offline" if offline else "online", "run_at": now.isoformat(timespec="seconds"),
           "db": str(db_path), "keys": keys, "sessions": sessions, "fetched": 0, "from_cache": 0, "missing": [],
           "errors": [], "rows_1m": 0, "rows_day": 0}
    secrets = []
    if client is None and not offline:
        from qtn.config import Config
        from qtn.upstox import UpstoxClient
        client = UpstoxClient(Config())
    if client is not None:
        try:
            secrets.append(client.access_token())     # only so it can be redacted from any error text; never printed
        except Exception:
            pass
    red = Redactor(secrets)
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path)
    try:
        db.executescript(SCHEMA)
        for key in keys:
            for unit, table in (("minutes", "index_bars_1m"), ("days", "index_bars_day")):
                for ym, frm, to, complete in month_windows(sessions, today):
                    hit = _cached(cache, key, unit, ym)
                    candles = None
                    use_cache = offline or (hit is not None and hit.stem.endswith("_" + to) and complete)
                    if use_cache and hit is not None:
                        try:
                            candles = json.loads(hit.read_text())
                            rep["from_cache"] += 1
                        except ValueError:
                            candles = None
                    if candles is None and not offline:
                        try:
                            candles = client.historical_candles(key, unit, 1, to, frm)
                            rep["fetched"] += 1
                            _write_json(cache / _slug(key) / ("%s_%s_%s.json" % (unit, ym, to)), candles)
                        except Exception as exc:
                            rep["errors"].append({"key": key, "unit": unit, "month": ym,
                                                  "error": "%s: %s" % (type(exc).__name__, red(exc))})
                            continue
                    if candles is None:
                        rep["missing"].append({"key": key, "unit": unit, "month": ym})
                        continue
                    rows = _rows(key, candles, "upstox_historical", keep if unit == "minutes" else None)
                    db.executemany("INSERT OR REPLACE INTO %s VALUES(?,?,?,?,?,?,?,?,?)" % table, rows)
                    rep["rows_1m" if unit == "minutes" else "rows_day"] += len(rows)
            # today's session: intraday endpoint after the close only (never cached; never the historical API)
            if today.isoformat() in keep and not offline and now.strftime("%H:%M") >= "15:30":
                try:
                    rows = _rows(key, client.intraday_candles(key, "minutes", 1), "upstox_intraday", {today.isoformat()})
                    db.executemany("INSERT OR REPLACE INTO index_bars_1m VALUES(?,?,?,?,?,?,?,?,?)", rows)
                    rep["rows_1m"] += len(rows)
                    rep["fetched"] += 1
                except Exception as exc:
                    rep["errors"].append({"key": key, "unit": "intraday", "month": today.isoformat()[:7],
                                          "error": "%s: %s" % (type(exc).__name__, red(exc))})
        db.commit()
        cov = {}
        for k, d, n in db.execute("SELECT instrument_key, substr(start_ist,1,10), count(*) FROM index_bars_1m "
                                  "GROUP BY 1, 2"):
            cov.setdefault(d, {})[k] = n
        rep["coverage"] = {s: {k: cov.get(s, {}).get(k, 0) for k in keys} for s in sessions}
        rep["incomplete_sessions"] = [s for s in sessions if any(cov.get(s, {}).get(k, 0) < SESSION_MINUTES for k in keys)]
        db.execute("INSERT INTO backfill_runs VALUES(?,?,?,?)",
                   (datetime.now(timezone.utc).isoformat(timespec="seconds"), POLICY, rep["mode"], json.dumps(rep)))
        db.commit()
    finally:
        db.close()
    _write_json(root / "backfill_report.json", rep)
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(prog="index_backfill", description=__doc__.split("\n")[0])
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--offline", action="store_true", help="cache only; no network")
    ap.add_argument("--keys", nargs="*", default=None, help="NSE_INDEX keys (default: %s)" % ", ".join(DEFAULT_KEYS))
    ap.add_argument("--with-sectors", action="store_true", help="also the display sector indices")
    a = ap.parse_args(argv)
    keys = list(a.keys or DEFAULT_KEYS)
    if a.with_sectors:
        from qtn.desk import SECTOR_INDICES
        keys += [k for k in SECTOR_INDICES if k not in keys]
    rep = run(data_dir=a.data_dir, offline=a.offline, keys=keys)
    print("%s %s: %d sessions, %d keys; fetched %d, cache %d; rows 1m %d, day %d" % (
        POLICY, rep["mode"], len(rep["sessions"]), len(rep["keys"]), rep["fetched"], rep["from_cache"],
        rep["rows_1m"], rep["rows_day"]))
    print("  incomplete sessions (<%d bars for some key): %s" % (SESSION_MINUTES, ", ".join(rep["incomplete_sessions"]) or "none"))
    for m in rep["missing"]:
        print("  missing (no cache, offline): %s %s %s" % (m["key"], m["unit"], m["month"]))
    for e in rep["errors"]:
        print("  error: %s %s %s: %s" % (e["key"], e["unit"], e["month"], e["error"]))
    print("  db: %s" % rep["db"])
    return 1 if rep["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
