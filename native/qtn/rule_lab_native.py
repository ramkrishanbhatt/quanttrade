"""Native Intraday Rule Lab: Chartink's per-rule experiments run on Upstox columns. Research only; never orders.

Mirrors chrome_capture_test/rule_lab.py (one trial per symbol/rule/config hash/session, fixed entry = observed LTP,
directional 15m VWAP trail that never loosens, breakeven after an observed +1%, exit on the observed trail cross or
15:30). It never touches the trading runners or their ledgers: it runs as a separate process that reads the running
app's /api/columns once per completed minute, keeps its own SQLite file and writes web/rule_lab_native_report.json
(served by the app as a static file, so no app restart is needed).

usage: python3 -B -m qtn.rule_lab_native [--app http://127.0.0.1:8788] [--once]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sqlite3
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
APP_ROOT = Path(__file__).resolve().parent.parent
RULES_DIR = APP_ROOT / "rules" / "lab"
DB_PATH = APP_ROOT / "data" / "rule_lab_native.sqlite3"
REPORT = APP_ROOT / "web" / "rule_lab_native_report.json"
UNIVERSE_CSV = APP_ROOT / "data" / "ind_niftytotalmarket_list.csv"
MAX_COLUMN_AGE_S = 180


def numeric(value):
    try:
        n = float(str(value).replace(",", "").replace("₹", ""))
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def evaluate(node, row):
    """Three-valued AND/OR; missing is unknown, never a passing comparison."""
    if "all" in node or "any" in node:
        key = "all" if "all" in node else "any"
        values = [evaluate(n, row) for n in node[key]]
        if key == "all":
            return False if False in values else (None if None in values else True)
        return True if True in values else (None if None in values else False)
    a = numeric(row.get(node["field"]))
    b = numeric(row.get(node["other"])) if "other" in node else numeric(node["value"])
    if a is None or b is None:
        return None
    return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[node["op"]]


def prepare(columns_by_symbol):
    """Lower-case Chartink-named columns per symbol, plus the turnover proxy used by the rules."""
    rows = {}
    for sym, cols in columns_by_symbol.items():
        row = {k.lower(): v for k, v in cols.items()}
        price, volume = numeric(row.get("ltp")), numeric(row.get("daily volume"))
        row["turnover_proxy"] = price * volume if price and volume is not None else None
        rows[sym] = row
    return rows


def config_hash(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:16]


def load_configs(rules_dir=RULES_DIR):
    configs = [json.loads(p.read_text()) for p in sorted(Path(rules_dir).glob("rules_*.json"))]
    return [c for c in configs if c.get("enabled", True)]


def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS lab_config(hash TEXT PRIMARY KEY, config_json TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS lab_batches(observed TEXT, hash TEXT, PRIMARY KEY(observed, hash));
    CREATE TABLE IF NOT EXISTS lab_trials(session TEXT, hash TEXT, symbol TEXT, payload TEXT, PRIMARY KEY(session, hash, symbol));
    CREATE TABLE IF NOT EXISTS lab_events(session TEXT, hash TEXT, symbol TEXT, observed TEXT, kind TEXT, payload TEXT,
      PRIMARY KEY(session, hash, symbol, observed, kind));
    """)


def session_valid(observed, now):
    """Fresh completed-minute columns inside 09:15-15:30 IST of the same day."""
    o, n = datetime.fromisoformat(observed).astimezone(IST), now.astimezone(IST)
    in_session = (9, 15) <= (o.hour, o.minute) <= (15, 30)
    return in_session and o.date() == n.date() and (n - o).total_seconds() <= MAX_COLUMN_AGE_S


def process(db, observed, configs, rows, now):
    valid = session_valid(observed, now)
    session = datetime.fromisoformat(observed).astimezone(IST).date().isoformat()
    local = datetime.fromisoformat(observed).astimezone(IST)
    for config in configs:
        key = config_hash(config)
        db.execute("INSERT OR IGNORE INTO lab_config VALUES (?,?)", (key, json.dumps(config, sort_keys=True)))
        if not valid or db.execute("SELECT 1 FROM lab_batches WHERE observed=? AND hash=?", (observed, key)).fetchone():
            continue
        direction = 1 if config["side"] == "long" else -1
        existing = {s: json.loads(p) for s, p in db.execute(
            "SELECT symbol, payload FROM lab_trials WHERE session=? AND hash=?", (session, key))}
        for symbol in sorted(set(rows) | set(existing)):
            row = rows.get(symbol, {})
            p = numeric(row.get("ltp"))
            usable = p is not None and p > 0
            stop = numeric(row.get(config["stop_field"]))
            risk = direction * (p - stop) / p * 100 if usable and stop is not None else None
            row = dict(row, risk_pct=risk, entry_minutes_ist=local.hour * 60 + local.minute)
            passed = evaluate(config["entry"], row) if usable else None
            trial = existing.get(symbol)
            if trial is None:
                if passed is not True:
                    continue
                trial = dict(symbol=symbol, side=config["side"], entry=p, call_time=observed, last_time=observed, ltp=p,
                             stop=stop, initial_stop=stop, mfe=0.0, mae=0.0, since_call=0.0, state="OPEN", stale=False,
                             profit_protection_reached=False, gaps=0)
                db.execute("INSERT OR IGNORE INTO lab_events VALUES (?,?,?,?,?,?)",
                           (session, key, symbol, observed, "ENTRY", json.dumps(trial)))
            elif trial["state"] == "OPEN":
                trial["stale"] = not usable
                if usable:
                    gap = (datetime.fromisoformat(observed) - datetime.fromisoformat(trial["last_time"])).total_seconds()
                    trial["gaps"] += int(gap > 120)
                    gain = direction * (p / trial["entry"] - 1) * 100
                    trial.update(ltp=p, last_time=observed, since_call=gain, mfe=max(trial["mfe"], gain), mae=min(trial["mae"], gain))
                    if gain >= 1 and not trial["profit_protection_reached"]:
                        trial["profit_protection_reached"] = True
                        trial["first_one_pct_time"] = observed
                    # A newly calculated stop cannot be hit retroactively in this observation.
                    hit = direction * (p - trial["stop"]) <= 0
                    if hit or (local.hour, local.minute) >= (15, 30):
                        trial.update(state="TRAIL HIT" if hit else "SESSION END", exit_price=p, exit_time=observed, result_pct=gain)
                        db.execute("INSERT OR IGNORE INTO lab_events VALUES (?,?,?,?,?,?)",
                                   (session, key, symbol, observed, "EXIT", json.dumps(trial)))
                    else:
                        candidates = [trial["stop"]]
                        if stop is not None and stop > 0 and direction * (p - stop) > 0:
                            candidates.append(stop)
                        if trial["profit_protection_reached"]:
                            candidates.append(trial["entry"])
                        new_stop = max(candidates) if direction == 1 else min(candidates)
                        if new_stop != trial["stop"]:
                            trial["stop"] = new_stop
                            db.execute("INSERT OR IGNORE INTO lab_events VALUES (?,?,?,?,?,?)",
                                       (session, key, symbol, observed, "TRAIL", json.dumps({"stop": new_stop, "time": observed})))
            db.execute("INSERT OR REPLACE INTO lab_trials VALUES (?,?,?,?)", (session, key, symbol, json.dumps(trial)))
        db.execute("INSERT INTO lab_batches VALUES (?,?)", (observed, key))
    return valid, session


def report(db, configs, session, observed, valid):
    strategies = []
    for c in configs:
        key = config_hash(c)
        trials = [json.loads(r[0]) for r in db.execute("SELECT payload FROM lab_trials WHERE session=? AND hash=?", (session, key))]
        closed = [t for t in trials if t["state"] != "OPEN"]
        wins = sum(t["result_pct"] > 0 for t in closed)
        losses = sum(t["result_pct"] < 0 for t in closed)
        strategies.append(dict(config=c, hash=key, trials=trials, calls=len(trials), closed=len(closed), wins=wins, losses=losses,
                               flats=len(closed) - wins - losses, win_rate=100 * wins / len(closed) if closed else None,
                               mean_closed_pct=sum(t["result_pct"] for t in closed) / len(closed) if closed else None,
                               protected=sum(t["profit_protection_reached"] for t in trials)))
    return dict(session=session, captured_at=observed, source_fresh=valid, source="Upstox native columns (/api/columns)",
                strategies=strategies,
                note="Forward-only research on completed-minute Upstox columns. Observed-price exits, before costs; not fills "
                     "or validated win probabilities. Chartink's 5m buy/sell quantity clauses are removed (Upstox does not "
                     "provide executed buy/sell quantity). No automatic promotion.")


def write_report(rep, target=REPORT):
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(rep, indent=1))
    temp.replace(target)


def fetch_columns(app, symbols):
    def one(sym):
        try:
            url = app + "/api/columns?symbol=" + urllib.parse.quote(sym)
            return sym, json.loads(urllib.request.urlopen(url, timeout=10).read())
        except Exception:
            return sym, {}
    with ThreadPoolExecutor(6) as ex:
        res = dict(ex.map(one, symbols))
    times = sorted({d["columns_time"] for d in res.values() if d.get("columns_time")})
    if not times:
        return None, {}
    observed = times[-1]            # only symbols evaluated at the newest completed minute are used
    return observed, {s: d["columns"] for s, d in res.items() if d.get("columns_time") == observed}


def run_once(app, symbols, db_path=DB_PATH, now=None):
    configs = load_configs()
    observed, cols = fetch_columns(app, symbols)
    if observed is None:
        return None
    with sqlite3.connect(db_path) as db:
        setup(db)
        valid, session = process(db, observed, configs, prepare(cols), now or datetime.now(timezone.utc))
        rep = report(db, configs, session, observed, valid)
    write_report(rep)
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="http://127.0.0.1:8788")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    symbols = [r["Symbol"] for r in csv.DictReader(UNIVERSE_CSV.open())]
    last = None
    while True:
        try:
            rep = run_once(a.app, symbols)
            if rep and rep["captured_at"] != last:
                last = rep["captured_at"]
                print("%s  %s  %s" % (datetime.now(IST).strftime("%H:%M:%S"), last,
                                      "  ".join("%s=%d/%d" % (s["config"]["id"], s["calls"], s["closed"]) for s in rep["strategies"])), flush=True)
        except Exception as e:                       # the lab must never stop on one bad cycle
            print("rule lab cycle failed:", e, flush=True)
        if a.once:
            return
        time.sleep(20)


if __name__ == "__main__":
    main()
