"""DATA_RETENTION_V1 (HOSTED-NATIVE-V1, 21 Nov 2026): keep the server's database near-constant in size.

Deletes ONLY raw evaluation rows, ONLY for sessions older than the keep window, and ONLY after that session's
DAILY_LEARN_V1 file verifies (SHA-256 against the index + the database still holds the recorded row counts):

  stage 1, sessions older than the newest `keep_sessions` (default 5):
      funnel, family_events, calls (by session_date); price_path, trail_history (for that session's positions)
  stage 2, days older than the newest `candle_sessions` (default 10; card charts read these):
      candles_1m

Never touched: positions, daily_summary, pattern_daily, exit_events, runs, rulesets, meta, universe_versions,
news_items, the Core ledger (core/core_paper.sqlite3), MAST ledgers, reports and the learn files themselves.
Deletes run in small committed batches; every day/table is written to data/learn/prune_log.jsonl before (started)
and after (done), so an interrupted prune resumes instead of failing verification forever.
VACUUM (returns the freed space to the disk) runs only when the app is stopped (instance lock free) and the disk has
room for a full copy of the database.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import daily_learn as dl

RETENTION_ID = "DATA_RETENTION_V1"
STAGE1 = ("funnel", "family_events", "calls", "price_path", "trail_history")
STAGE2 = ("candles_1m",)
LOG = "prune_log.jsonl"


def _key(con, table):
    """Row identity for batched deletes: rowid, or the PRIMARY KEY columns of a WITHOUT ROWID table (the live
    funnel, family_events and candles_1m are WITHOUT ROWID)."""
    try:
        con.execute("SELECT rowid FROM %s LIMIT 1" % table).fetchall()
        return "rowid"
    except sqlite3.OperationalError:
        cols = sorted((r[5], r[1]) for r in con.execute("PRAGMA table_info('%s')" % table) if r[5] > 0)
        return "(" + ", ".join(c for _, c in cols) + ")"


def _scopes(con, table, day):
    """(where, args) pieces that together cover one day of `table`. Tables keyed by (strategy, session_date, ...)
    are split per strategy so each delete uses the primary-key prefix instead of scanning millions of rows."""
    if table in ("price_path", "trail_history"):
        return [("position_id IN (SELECT id FROM positions WHERE session_date=?)", (day,))]
    if table == "candles_1m":
        return [("start_ist >= ? AND start_ist < ?", dl.day_args(table, day))]
    cols = {r[1] for r in con.execute("PRAGMA table_info('%s')" % table)}
    if "strategy" in cols:
        strategies = [s for (s,) in con.execute("SELECT DISTINCT strategy FROM %s" % table)]
        return [("strategy=? AND session_date=?", (s, day)) for s in strategies]
    return [("session_date=?", (day,))]


def _delete_day(con, table, day, batch):
    key, total = _key(con, table), 0
    for where, args in _scopes(con, table, day):
        sql = "DELETE FROM %s WHERE %s IN (SELECT %s FROM %s WHERE %s LIMIT ?)" % (
            table, key, key.strip("()"), table, where)
        while True:
            n = con.execute(sql, tuple(args) + (batch,)).rowcount
            con.commit()
            total += n
            if n < batch:
                break
    return total


def _log(learn_dir, **rec):
    learn_dir.mkdir(parents=True, exist_ok=True)
    rec["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(learn_dir / LOG, "a") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _started(learn_dir):
    """{(day, table)} whose prune started but never finished (resume these without re-verifying their counts)."""
    p = learn_dir / LOG
    state = {}
    if p.is_file():
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            state[(r.get("day"), r.get("table"))] = r.get("status")
    return {k for k, v in state.items() if v == "started"}


def _stage(con, db_path, learn_dir, days, tables, dry_run, batch, report, pruned_key, skipped_key):
    started = _started(learn_dir)
    for d in days:
        present = [t for t in tables if con.execute(dl.count_sql(t), dl.day_args(t, d)).fetchone()[0] > 0]
        if not present:
            continue                                          # already pruned
        f = dl.latest_file(learn_dir, d)
        check = [t for t in present if (d, t) not in started]
        v = dl.verify(db_path, f, tables=check) if f is not None else {"ok": False, "problems": ["no learn file"]}
        if f is not None and (not check or v["ok"]):
            # resumed tables were partly deleted; their file must still match its checksum
            v = v if check else dl.verify(db_path, f, tables=())
        if not v["ok"]:
            report[skipped_key].append(d)
            report["problems"][d] = v["problems"]
            continue
        report[pruned_key].append(d)
        if dry_run:
            continue
        for t in present:
            _log(learn_dir, day=d, table=t, status="started", learn_file=f.name)
            n_total = _delete_day(con, t, d, batch)
            _log(learn_dir, day=d, table=t, status="done", rows=n_total)
            report["rows_deleted"][t] = report["rows_deleted"].get(t, 0) + n_total


def prune(db_path, learn_dir, keep_sessions=5, candle_sessions=10, dry_run=False, batch=20000):
    learn_dir = Path(learn_dir)
    report = {"retention_id": RETENTION_ID, "keep_sessions": keep_sessions, "candle_sessions": candle_sessions,
              "dry_run": dry_run, "pruned_sessions": [], "skipped_not_learned": [], "pruned_candle_days": [],
              "candle_skipped_not_learned": [], "rows_deleted": {}, "problems": {}}
    days = dl.sessions_in(db_path)
    con = sqlite3.connect(str(db_path), timeout=60)
    try:
        con.execute("PRAGMA busy_timeout=60000")
        have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        old = days[:-keep_sessions] if len(days) > keep_sessions else []
        _stage(con, db_path, learn_dir, old, [t for t in STAGE1 if t in have], dry_run, batch, report,
               "pruned_sessions", "skipped_not_learned")
        if "candles_1m" in have:
            cdays = sorted(d for (d,) in con.execute("SELECT DISTINCT substr(start_ist,1,10) FROM candles_1m") if d)
            cold = cdays[:-candle_sessions] if len(cdays) > candle_sessions else []
            _stage(con, db_path, learn_dir, cold, list(STAGE2), dry_run, batch, report,
                   "pruned_candle_days", "candle_skipped_not_learned")
    finally:
        con.close()
    return report


def app_running(data_dir):
    from .ops import InstanceLock
    try:
        lock = InstanceLock(Path(data_dir)).acquire()
    except RuntimeError:
        return True
    lock.release()
    return False


def vacuum(db_path, data_dir):
    """Return freed pages to the disk. Refused while the app runs or without room for a full copy."""
    db_path = Path(db_path)
    from .ops import InstanceLock
    try:
        lock = InstanceLock(Path(data_dir)).acquire()
    except RuntimeError:
        return {"done": False, "reason": "app running (instance lock held)"}
    try:
        size = db_path.stat().st_size
        free = shutil.disk_usage(str(db_path.parent)).free
        if free < size * 1.2 + (256 << 20):
            return {"done": False, "reason": "not enough free disk for VACUUM (%d MB free, db %d MB)" % (free >> 20, size >> 20)}
        con = sqlite3.connect(str(db_path), timeout=60)
        try:
            con.execute("VACUUM")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()
        return {"done": True, "bytes_before": size, "bytes_after": db_path.stat().st_size}
    finally:
        lock.release()


def rotate_backups(backup_root, keep=7):
    """Keep the newest `keep` backup sets whose MANIFEST says all_ok, plus anything newer than the oldest kept one.
    Older sets are deleted. Never deletes when fewer than `keep` verified sets exist."""
    root = Path(backup_root)
    if not root.is_dir():
        return []
    sets = []
    for d in sorted(p for p in root.iterdir() if p.is_dir() and (p / "MANIFEST.json").is_file()):
        try:
            ok = json.loads((d / "MANIFEST.json").read_text()).get("all_ok") is True
        except ValueError:
            ok = False
        sets.append((d, ok))
    good = [d for d, ok in sets if ok]
    if len(good) <= keep:
        return []
    oldest_kept = good[-keep]
    removed = []
    for d, _ok in sets:
        if d.name < oldest_kept.name:
            shutil.rmtree(d)
            removed.append(d.name)
    return removed
