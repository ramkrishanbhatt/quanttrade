"""Lean SQLite store for the native app (separate from every legacy database).

Writer policy: one writer thread (the engine loop) using short transactions; the HTTP server reads.
WAL journal, synchronous=NORMAL, bounded rows: completed 1m candles, family events (one row per family x bucket),
confluence/funnel rows (one per symbol x side x bucket), positions (one row per paper position, upserted),
trailing changes, sampled price paths, exit events, daily summaries. No full universe rows per cycle.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 2  # v2: rows namespaced by config hash (strategy column = "<id>@<hash>"), rulesets table

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY, started_utc TEXT, provider TEXT, code_hash TEXT,
  main_ruleset TEXT, main_hash TEXT, shadow_ruleset TEXT, shadow_hash TEXT, universe_sha TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS universe_versions(sha TEXT PRIMARY KEY, index_name TEXT, built_ist TEXT,
  constituents INT, mapped INT, exceptions_json TEXT);
CREATE TABLE IF NOT EXISTS candles_1m(instrument_key TEXT, start_ist TEXT, o REAL, h REAL, l REAL, c REAL, v INT,
  source TEXT, PRIMARY KEY(instrument_key, start_ist)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS family_events(strategy TEXT, session_date TEXT, symbol TEXT, family TEXT, side TEXT,
  bucket_end TEXT, event_time TEXT, processed_utc TEXT, live INT, credit_group TEXT,
  PRIMARY KEY(strategy, session_date, symbol, family, bucket_end)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_events_bucket ON family_events(strategy, session_date, bucket_end);
CREATE TABLE IF NOT EXISTS funnel(strategy TEXT, session_date TEXT, symbol TEXT, side TEXT, bucket_end TEXT,
  classification TEXT, reasons_json TEXT, groups_json TEXT, families_json TEXT, live INT,
  PRIMARY KEY(strategy, session_date, symbol, side, bucket_end)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY, strategy TEXT, session_date TEXT, symbol TEXT, side TEXT,
  rules_version TEXT, payload_json TEXT, updated_utc TEXT);
CREATE INDEX IF NOT EXISTS ix_calls_session ON calls(session_date, strategy);
CREATE TABLE IF NOT EXISTS positions(id TEXT PRIMARY KEY, strategy TEXT, session_date TEXT, symbol TEXT, side TEXT,
  rules_version TEXT, state TEXT, payload_json TEXT, updated_utc TEXT);
CREATE INDEX IF NOT EXISTS ix_pos_session ON positions(session_date, strategy);
CREATE TABLE IF NOT EXISTS trail_history(position_id TEXT, t TEXT, stop REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS price_path(position_id TEXT, t TEXT, ltp REAL, source TEXT);
CREATE INDEX IF NOT EXISTS ix_path ON price_path(position_id);
CREATE TABLE IF NOT EXISTS exit_events(position_id TEXT, family TEXT, signal_time TEXT, receipt_utc TEXT,
  processed_utc TEXT, quote_time TEXT, price REAL, status TEXT);
CREATE TABLE IF NOT EXISTS rulesets(config_hash TEXT PRIMARY KEY, ruleset_id TEXT, version TEXT, role TEXT,
  ruleset_json TEXT, first_seen_utc TEXT);
CREATE TABLE IF NOT EXISTS daily_summary(strategy TEXT, session_date TEXT, payload_json TEXT, updated_utc TEXT,
  PRIMARY KEY(strategy, session_date));
"""


log = logging.getLogger("qtn.ledger")

class Ledger:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.health = {"commit_failures": 0, "last_commit_error": None, "last_commit_error_utc": None}
        with self.lock:
            if self.path != ":memory:":
                self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.executescript(SCHEMA)
            self.db.execute("INSERT OR IGNORE INTO meta VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
            v = self.db.execute("SELECT v FROM meta WHERE k='schema_version'").fetchone()[0]
            if v != str(SCHEMA_VERSION):
                # v1 rows were keyed by strategy name only: they are retained untouched and simply never loaded
                # by a hash-namespaced runner (no silent merge). Record the migration explicitly.
                self.db.execute("INSERT OR REPLACE INTO meta VALUES('migrated_from', ?)", (v,))
                self.db.execute("UPDATE meta SET v=? WHERE k='schema_version'", (str(SCHEMA_VERSION),))

    def tx(self, fn):
        with self.lock:
            self.db.execute("BEGIN")
            try:
                out = fn(self.db)
                self.db.execute("COMMIT")
                return out
            except Exception as e:
                # a failed COMMIT (e.g. SQLITE_FULL) may already have ended the transaction; keep the original error
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                if isinstance(e, sqlite3.Error):
                    from datetime import datetime, timezone
                    self.health.update(commit_failures=self.health["commit_failures"] + 1,
                                       last_commit_error="%s: %s" % (type(e).__name__, str(e)[:200]),
                                       last_commit_error_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                    log.error("ledger write failed (%d so far): %s", self.health["commit_failures"], e)
                raise

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ---- writers ----
    def record_run(self, row: dict):
        self.tx(lambda d: d.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,?,?,?,?)", (
            row["run_id"], row["started_utc"], row["provider"], row["code_hash"], row["main_ruleset"], row["main_hash"],
            row["shadow_ruleset"], row["shadow_hash"], row.get("universe_sha"), row.get("note"))))

    def record_universe(self, u: dict):
        v = u["version"]
        self.tx(lambda d: d.execute("INSERT OR IGNORE INTO universe_versions VALUES(?,?,?,?,?,?)", (
            v["constituents_sha256"], v["index"], v["built_at_ist"], v["constituent_count"], v["mapped_count"],
            json.dumps(u["exceptions"]))))

    def save_candles(self, key, bars):
        rows = [(key, b.start.isoformat(), b.open, b.high, b.low, b.close, int(b.volume), b.source) for b in bars]
        if rows:
            self.tx(lambda d: d.executemany("INSERT OR REPLACE INTO candles_1m VALUES(?,?,?,?,?,?,?,?)", rows))

    def add_events(self, rows):
        if rows:
            self.tx(lambda d: d.executemany("INSERT OR IGNORE INTO family_events VALUES(?,?,?,?,?,?,?,?,?,?)", rows))

    def add_funnel(self, rows):
        """Live rows replace; backfill rows (live=0, e.g. restart catch-up without as-of quotes) only fill gaps and
        never overwrite the live evidence recorded at the time (2026-10-21 restart finding)."""
        live = [r for r in rows if r[9]]
        back = [r for r in rows if not r[9]]
        if live:
            self.tx(lambda d: d.executemany("INSERT OR REPLACE INTO funnel VALUES(?,?,?,?,?,?,?,?,?,?)", live))
        if back:
            self.tx(lambda d: d.executemany("INSERT OR IGNORE INTO funnel VALUES(?,?,?,?,?,?,?,?,?,?)", back))

    def upsert_call(self, call: dict, now_utc: str):
        self.tx(lambda d: d.execute("INSERT OR REPLACE INTO calls VALUES(?,?,?,?,?,?,?,?)", (
            call["key"], call["strategy"], call["session_date"], call["symbol"], call["side"], call["rules_version"],
            json.dumps(call, default=str), now_utc)))

    def upsert_position(self, p: dict, now_utc: str):
        self.tx(lambda d: d.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?,?,?,?,?,?)", (
            p["id"], p["strategy"], p["session_date"], p["symbol"], p["side"], p["rules_version"], p["paper_state"],
            json.dumps(p, default=str), now_utc)))

    def add_trail(self, pid, t, stop, reason):
        self.tx(lambda d: d.execute("INSERT INTO trail_history VALUES(?,?,?,?)", (pid, t, stop, reason)))

    def add_path(self, pid, t, ltp, source):
        self.tx(lambda d: d.execute("INSERT INTO price_path VALUES(?,?,?,?)", (pid, t, ltp, source)))

    def add_exit_event(self, row):
        self.tx(lambda d: d.execute("INSERT INTO exit_events VALUES(?,?,?,?,?,?,?,?)", row))

    def save_summary(self, strategy, session, payload, now_utc):
        self.tx(lambda d: d.execute("INSERT OR REPLACE INTO daily_summary VALUES(?,?,?,?)", (
            strategy, session, json.dumps(payload, default=str), now_utc)))

    def save_ruleset(self, config_hash, rs):
        from datetime import datetime, timezone
        self.tx(lambda d: d.execute("INSERT OR IGNORE INTO rulesets VALUES(?,?,?,?,?,?)", (
            config_hash, rs.get("ruleset_id"), rs.get("version"), rs.get("role"), json.dumps(rs, sort_keys=True),
            datetime.now(timezone.utc).isoformat(timespec="seconds"))))

    def ruleset(self, config_hash):
        r = self.q("SELECT ruleset_json FROM rulesets WHERE config_hash=?", (config_hash,))
        return json.loads(r[0]["ruleset_json"]) if r else None

    def open_position_hashes(self, session):
        return sorted({p.get("ruleset_hash") for p in self.positions(session)
                       if not p.get("return_frozen") and p.get("ruleset_hash")})

    # ---- readers ----
    def positions(self, session=None):
        sql = "SELECT payload_json FROM positions" + (" WHERE session_date=?" if session else "") + " ORDER BY id"
        return [json.loads(r["payload_json"]) for r in self.q(sql, (session,) if session else ())]

    def calls(self, session=None):
        sql = "SELECT payload_json FROM calls" + (" WHERE session_date=?" if session else "") + " ORDER BY id"
        return [json.loads(r["payload_json"]) for r in self.q(sql, (session,) if session else ())]

    def events(self, strategy, session):
        return self.q("SELECT * FROM family_events WHERE strategy=? AND session_date=? ORDER BY bucket_end", (strategy, session))

    def funnel(self, strategy, session):
        return self.q("SELECT * FROM funnel WHERE strategy=? AND session_date=?", (strategy, session))

    def summaries(self, session=None):
        sql = "SELECT payload_json FROM daily_summary" + (" WHERE session_date=?" if session else "")
        return [json.loads(r["payload_json"]) for r in self.q(sql, (session,) if session else ())]


# ---------------- accounting (pure; frozen convention FREEZE_UI_ACCOUNTING_V1) ----------------

def sign(side):
    return 1 if side == "long" else -1


def modeled_costs(p: dict, cost_cfg: dict):
    """Indicative intraday equity costs on entry+exit notional. Returns None if position not closed."""
    if not p.get("return_frozen") or p.get("exit_price") is None:
        return None
    q, e, x = p["quantity"], p["entry_price"], p["exit_price"]
    buy_val, sell_val = (q * e, q * x) if p["side"] == "long" else (q * x, q * e)
    br = lambda v: min(cost_cfg.get("brokerage_per_order_inr", 20.0), v * cost_cfg.get("brokerage_pct_cap", 0.1) / 100)
    brokerage = br(buy_val) + br(sell_val)
    stt = sell_val * cost_cfg.get("stt_sell_pct", 0.025) / 100
    txn = (buy_val + sell_val) * cost_cfg.get("exchange_txn_pct", 0.00297) / 100
    sebi = (buy_val + sell_val) * cost_cfg.get("sebi_pct", 0.0001) / 100
    stamp = buy_val * cost_cfg.get("stamp_buy_pct", 0.003) / 100
    gst = (brokerage + txn + sebi) * cost_cfg.get("gst_pct", 18.0) / 100
    total = brokerage + stt + txn + sebi + stamp + gst
    return {"total": round(total, 2), "brokerage": round(brokerage, 2), "stt": round(stt, 2), "exchange": round(txn, 2),
            "sebi": round(sebi, 4), "stamp": round(stamp, 2), "gst": round(gst, 2), "status": cost_cfg.get("status")}


def strategy_summary(positions: list, strategy: str, rules_version: str, session: str, shadow: bool,
                     now_iso: str = None) -> dict:
    """Weighted strategy accounting. D = sum(qty x entry) of today's positions; Booked% + Open% = Day%."""
    ps = [p for p in positions if p.get("strategy") == strategy and p.get("session_date") == session]
    D = sum(p["quantity"] * p["entry_price"] for p in ps)
    booked = open_pnl = 0.0
    n_open = n_exit = n_pending = stale = missing = 0
    closed_pos = 0
    exit_alert_exits = 0
    deployed = 0.0
    valuation_times = []
    stale_times = []
    net_costs = 0.0
    for p in ps:
        s = sign(p["side"])
        if p.get("return_frozen"):
            n_exit += 1
            pnl = s * (p["exit_price"] - p["entry_price"]) * p["quantity"]
            booked += pnl
            closed_pos += 1 if pnl > 0 else 0
            if str(p.get("exit_reason", "")).startswith("EXIT FAMILY"):
                exit_alert_exits += 1
            if p.get("modeled_costs"):
                net_costs += p["modeled_costs"]["total"]
            continue
        n_open += 1
        deployed += p["quantity"] * p["entry_price"]
        if p.get("paper_state") == "EXIT PENDING QUOTE":
            n_pending += 1
        if p.get("ltp") is None:
            missing += 1
            continue
        if p.get("quote_stale"):
            stale += 1
            if p.get("valuation_time"):
                stale_times.append(p["valuation_time"])
            continue
        open_pnl += s * (p["ltp"] - p["entry_price"]) * p["quantity"]
        if p.get("valuation_time"):
            valuation_times.append(p["valuation_time"])
    valued = len(ps) - stale - missing
    pct = (lambda v: round(100.0 * v / D, 4) if D else None)
    status = "COMPLETE" if (stale + missing) == 0 else "INCOMPLETE"
    entries = sorted(p["entry_time"] for p in ps if p.get("entry_time"))
    return {
        "strategy": strategy, "rules_version": rules_version, "session": session, "shadow": shadow,
        "total_entry_value": round(D, 2), "deployed_value": round(deployed, 2),
        "booked_pnl": round(booked, 2), "open_pnl": round(open_pnl, 2),
        "overall_day_pct": pct(booked + open_pnl), "booked_contribution_pct": pct(booked),
        "open_contribution_pct": pct(open_pnl),
        "modeled_costs_closed": round(net_costs, 2),
        "booked_net_of_modeled_costs_pct": pct(booked - net_costs),
        "cost_status": "gross primary; modeled costs indicative (unverified rates); open positions' costs unknown",
        "open": n_open, "exited": n_exit, "pending": n_pending, "positions": len(ps),
        "stale_valuations": stale, "missing_valuations": missing,
        "coverage_pct": round(100.0 * valued / len(ps), 1) if ps else None,
        "status": status if ps else "NO POSITIONS",
        "closed_positive_rate": round(100.0 * closed_pos / n_exit, 1) if n_exit else None,
        "exit_alert_exits": exit_alert_exits,
        "first_entry": entries[0] if entries else None, "last_entry": entries[-1] if entries else None,
        "latest_valuation_time": max(valuation_times) if valuation_times else None,
        "oldest_stale_valuation_time": min(stale_times) if stale_times else None,
        "account_equity_return": "UNAVAILABLE (no paper starting capital configured)",
        "method": "Day% = 100 x (booked + open P/L) / sum(qty x entry); contributions share the denominator; "
                  "percentages are never summed or averaged across stocks.",
        "computed_at": now_iso,
    }
