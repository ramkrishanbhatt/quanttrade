"""Live ledger: a separate SQLite file for broker-confirmed state. It never opens a paper database.

Rows: order intents (persisted BEFORE any broker call), broker trades (unique trade id = executed quantity/price),
position lifecycles (one id per entry; a re-entry is a new lifecycle), controls (kill switch, reconciliation state,
baseline holdings) and an append-only audit trail.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

PAPER_DB_MARKERS = ("quanttrade_next.sqlite3", "mast_weekly", "quanttrade_evidence", "paper")

SCHEMA = """
CREATE TABLE IF NOT EXISTS intents(intent_id TEXT PRIMARY KEY, lifecycle_id TEXT, purpose TEXT, symbol TEXT,
  side TEXT, qty INT, limit_price REAL, state TEXT, client_ref TEXT UNIQUE, broker_order_id TEXT, filled_qty INT,
  avg_price REAL, last_seq INT, absent_checks INT, reason TEXT, created_utc TEXT, updated_utc TEXT);
CREATE TABLE IF NOT EXISTS fills(trade_id TEXT PRIMARY KEY, intent_id TEXT, symbol TEXT, side TEXT, qty INT,
  price REAL, fees REAL, ts TEXT, recorded_utc TEXT);
CREATE TABLE IF NOT EXISTS lifecycles(lifecycle_id TEXT PRIMARY KEY, symbol TEXT, state TEXT, opened_utc TEXT,
  closed_utc TEXT, session_date TEXT);
CREATE TABLE IF NOT EXISTS controls(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts_utc TEXT, kind TEXT, detail TEXT);
"""


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class LiveLedger:
    def __init__(self, path):
        p = str(path)
        name = Path(p).name.lower()
        if p != ":memory:" and ("live" not in name or any(m in name for m in PAPER_DB_MARKERS)):
            raise ValueError("live ledger must be its own file named *live*.sqlite3, never a paper database: %s" % p)
        self.db = sqlite3.connect(p, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")      # an intent must survive a crash before the broker call
        self.db.executescript(SCHEMA)

    # ---- generic ----
    def audit(self, kind, **detail):
        self.db.execute("INSERT INTO audit(ts_utc, kind, detail) VALUES(?,?,?)", (utc(), kind, json.dumps(detail, default=str)))

    def get(self, k, default=None):
        r = self.db.execute("SELECT v FROM controls WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def put(self, k, v):
        self.db.execute("INSERT INTO controls(k, v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    # ---- intents ----
    def add_intent(self, row):
        row = dict(row, filled_qty=0, avg_price=None, last_seq=0, absent_checks=0, created_utc=utc(), updated_utc=utc())
        cols = ",".join(row)
        self.db.execute("INSERT INTO intents(%s) VALUES(%s)" % (cols, ",".join("?" * len(row))), tuple(row.values()))
        self.audit("intent", **row)
        return row

    def update_intent(self, intent_id, **f):
        f["updated_utc"] = utc()
        self.db.execute("UPDATE intents SET %s WHERE intent_id=?" % ",".join("%s=?" % k for k in f),
                        (*f.values(), intent_id))
        self.audit("intent_update", intent_id=intent_id, **f)

    def intent(self, intent_id):
        r = self.db.execute("SELECT * FROM intents WHERE intent_id=?", (intent_id,)).fetchone()
        return dict(r) if r else None

    def intent_by(self, broker_order_id=None, client_ref=None):
        if broker_order_id:
            r = self.db.execute("SELECT * FROM intents WHERE broker_order_id=?", (broker_order_id,)).fetchone()
            if r:
                return dict(r)
        if client_ref:
            r = self.db.execute("SELECT * FROM intents WHERE client_ref=?", (client_ref,)).fetchone()
            return dict(r) if r else None
        return None

    def intents(self, where="1=1", args=()):
        return [dict(r) for r in self.db.execute("SELECT * FROM intents WHERE %s ORDER BY created_utc" % where, args)]

    # ---- fills ----
    def add_fill(self, t, intent_id):
        """Returns False for a trade id already recorded (duplicate or replayed update)."""
        try:
            self.db.execute("INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?)",
                            (t.trade_id, intent_id, t.symbol, t.side, t.qty, t.price, t.fees, t.ts, utc()))
        except sqlite3.IntegrityError:
            return False
        self.audit("fill", trade_id=t.trade_id, intent_id=intent_id, qty=t.qty, price=t.price, fees=t.fees)
        return True

    def fills(self, intent_id=None, lifecycle_id=None):
        if intent_id:
            q, a = "SELECT * FROM fills WHERE intent_id=?", (intent_id,)
        elif lifecycle_id:
            q, a = ("SELECT f.*, i.purpose FROM fills f JOIN intents i USING(intent_id) WHERE i.lifecycle_id=?",
                    (lifecycle_id,))
        else:
            q, a = "SELECT * FROM fills", ()
        return [dict(r) for r in self.db.execute(q + " ORDER BY recorded_utc", a)]

    # ---- lifecycles ----
    def add_lifecycle(self, lid, symbol, session_date):
        self.db.execute("INSERT INTO lifecycles VALUES(?,?,?,?,?,?)", (lid, symbol, "PENDING", utc(), None, session_date))

    def set_lifecycle(self, lid, state):
        self.db.execute("UPDATE lifecycles SET state=?, closed_utc=CASE WHEN ? IN ('CLOSED','VOID') THEN ? END "
                        "WHERE lifecycle_id=?", (state, state, utc(), lid))
        self.audit("lifecycle", lifecycle_id=lid, state=state)

    def lifecycles(self, where="1=1", args=()):
        return [dict(r) for r in self.db.execute("SELECT * FROM lifecycles WHERE %s ORDER BY opened_utc" % where, args)]
