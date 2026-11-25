"""DAILY_LEARN_V1 (HOSTED-NATIVE-V1, 21 Nov 2026): one compact, verifiable learn file per session.

data/learn/<YYYY-MM-DD>.json (then .v2.json, .v3.json ... if the day's data changed) plus data/learn/index.jsonl.

  * Read-only on the ledgers. Booked values (P/L, returns, exit reasons, MFE/MAE) are COPIED from the position and
    daily-summary records exactly as booked; nothing is recomputed, re-priced or relabelled.
  * Raw evaluation rows (funnel, family events, calls, candles) are reduced to counts and distributions, so a pruned
    day still answers: what qualified, what was rejected and why, which families fired, how each ruleset did, how
    trades exited, and whether the day's data was healthy (bars per minute, restarts).
  * `source_counts` holds the row count of every raw table for that day. DATA_RETENTION_V1 deletes a day's raw rows
    only after the file's SHA-256 matches the index and these counts still match the database.
  * Append-only: an unchanged day is never rewritten; a changed day gets a new version naming the one it supersedes.
  * Holds no user data, no holdings, no credentials. Paper research only.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import statistics
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

LEARN_ID = "DAILY_LEARN_V1"
SCHEMA = 1
INDEX = "index.jsonl"
POSITION_FIELDS = ("strategy", "symbol", "side", "rules_version", "entry_time", "exit_time", "entry_price", "exit_price",
                   "quantity", "quantity_source", "booked_pnl", "booked_pct", "exit_reason", "exit_basis", "mfe_pct",
                   "mae_pct", "post_exit_pct", "profit_protection_reached", "paper_state", "return_frozen",
                   "families", "exit_families", "initial_stop", "target1", "target2", "modeled_costs")
CORE_FIELDS = ("symbol", "side", "state", "horizon", "arm", "entry_session", "carry_session", "entry_time", "exit_time",
               "entry_price", "exit_price", "quantity", "quantity_source", "booked_pl", "booked_net_pl", "estimated_fees",
               "exit_reason", "mfe_pct", "mae_pct", "return_frozen", "entry_rank", "initial_stop", "target1", "target2",
               "holding_status", "holding_reason", "data_status", "version", "config_hash", "lifecycle_id")
# Raw tables whose per-day row counts are recorded (and later checked before pruning).
COUNTED = ("funnel", "family_events", "calls", "positions", "price_path", "trail_history", "exit_events", "candles_1m",
           "daily_summary")


def connect_ro(path):
    """Read-only connection. A cleanly closed WAL database (no -shm) cannot be opened mode=ro: fall back to a normal
    connection with query_only on."""
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=30)
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        return con
    except sqlite3.OperationalError:
        con = sqlite3.connect(str(path), timeout=30)
        con.execute("PRAGMA query_only=1")
        return con


def _tables(con):
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def count_sql(table):
    """(sql, uses_day) giving one session's row count for a raw table."""
    if table in ("price_path", "trail_history", "exit_events"):
        return ("SELECT count(*) FROM %s WHERE position_id IN (SELECT id FROM positions WHERE session_date=?)" % table)
    if table == "candles_1m":
        return "SELECT count(*) FROM candles_1m WHERE start_ist >= ? AND start_ist < ?"
    return "SELECT count(*) FROM %s WHERE session_date=?" % table


def day_args(table, day):
    return (day + "T", day + "U") if table == "candles_1m" else (day,)   # 'T' < any time < 'U' (ISO, same day)


def source_counts(con, day, tables=COUNTED):
    have = _tables(con)
    return {t: (con.execute(count_sql(t), day_args(t, day)).fetchone()[0] if t in have else None) for t in tables}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _mean(xs):
    xs = [x for x in xs if _num(x) is not None]
    return round(statistics.fmean(xs), 4) if xs else None


def _pick(d, fields):
    return {k: d.get(k) for k in fields if k in d}


def build_learn(db_path, core_db_path, day):
    con = connect_ro(db_path)
    try:
        have = _tables(con)
        doc = {"learn_id": LEARN_ID, "schema": SCHEMA, "session": day,
               "note": "Paper research only. Booked values copied from the ledgers, never recomputed. Not advice."}
        doc["runs"] = [dict(zip(("run_id", "started_utc", "code_hash", "main_ruleset", "main_hash"), r)) for r in con.execute(
            "SELECT run_id, started_utc, code_hash, main_ruleset, main_hash FROM runs WHERE substr(started_utc,1,10)=? "
            "ORDER BY started_utc", (day,))] if "runs" in have else []

        positions, strat = [], defaultdict(lambda: {"positions": 0, "exited": 0, "open": 0, "wins": 0, "losses": 0,
                                                     "booked_pnl_sum": 0.0, "_pct": [], "_mfe": [], "_mae": [],
                                                     "exit_reasons": Counter(), "sides": Counter()})
        for sid, strategy, state, payload in con.execute(
                "SELECT id, strategy, state, payload_json FROM positions WHERE session_date=? ORDER BY id", (day,)):
            p = json.loads(payload or "{}")
            rec = dict(_pick(p, POSITION_FIELDS), id=sid, strategy=strategy, state=state)
            positions.append(rec)
            s = strat[strategy]
            s["positions"] += 1
            s["sides"][p.get("side") or "?"] += 1
            if p.get("return_frozen") is True:
                s["exited"] += 1
                bp = _num(p.get("booked_pnl"))
                if bp is not None:
                    s["booked_pnl_sum"] = round(s["booked_pnl_sum"] + bp, 2)
                    s["wins" if bp > 0 else "losses"] += 1 if bp != 0 else 0
                s["_pct"].append(p.get("booked_pct"))
                s["exit_reasons"][p.get("exit_reason") or "UNKNOWN"] += 1
            else:
                s["open"] += 1
            s["_mfe"].append(p.get("mfe_pct"))
            s["_mae"].append(p.get("mae_pct"))
        doc["strategies"] = {k: {**{x: v[x] for x in ("positions", "exited", "open", "wins", "losses", "booked_pnl_sum")},
                                 "booked_pct_mean": _mean(v["_pct"]), "mfe_pct_mean": _mean(v["_mfe"]),
                                 "mae_pct_mean": _mean(v["_mae"]), "exit_reasons": dict(v["exit_reasons"]),
                                 "sides": dict(v["sides"])} for k, v in sorted(strat.items())}
        doc["positions"] = positions
        doc["daily_summary"] = {s: json.loads(pj or "{}") for s, pj in con.execute(
            "SELECT strategy, payload_json FROM daily_summary WHERE session_date=? ORDER BY strategy", (day,))} \
            if "daily_summary" in have else {}

        fun = defaultdict(lambda: {"by_classification": Counter(), "reasons": Counter(), "rows": 0, "live_rows": 0})
        if "funnel" in have:
            for strategy, cls, reasons, live in con.execute(
                    "SELECT strategy, classification, reasons_json, live FROM funnel WHERE session_date=?", (day,)):
                f = fun[strategy]
                f["rows"] += 1
                f["live_rows"] += 1 if live else 0
                f["by_classification"][cls or "?"] += 1
                try:
                    for r in json.loads(reasons or "[]"):
                        f["reasons"][str(r)] += 1
                except ValueError:
                    f["reasons"]["UNPARSEABLE"] += 1
        doc["funnel"] = {k: {"rows": v["rows"], "live_rows": v["live_rows"], "by_classification": dict(v["by_classification"]),
                             "top_reasons": dict(v["reasons"].most_common(25))} for k, v in sorted(fun.items())}

        fam = defaultdict(lambda: defaultdict(Counter))
        if "family_events" in have:
            for strategy, family, side, live, n in con.execute(
                    "SELECT strategy, family, side, live, count(*) FROM family_events WHERE session_date=? "
                    "GROUP BY strategy, family, side, live", (day,)):
                fam[strategy][family][("live_" if live else "replay_") + (side or "?")] += n
        doc["family_events"] = {s: {f: dict(c) for f, c in sorted(v.items())} for s, v in sorted(fam.items())}

        calls = defaultdict(lambda: {"count": 0, "by_status": Counter(), "sides": Counter()})
        if "calls" in have:
            for strategy, side, payload in con.execute(
                    "SELECT strategy, side, payload_json FROM calls WHERE session_date=?", (day,)):
                c = calls[strategy]
                c["count"] += 1
                c["sides"][side or "?"] += 1
                try:
                    c["by_status"][str(json.loads(payload or "{}").get("lifecycle_status") or "?")] += 1
                except ValueError:
                    c["by_status"]["UNPARSEABLE"] += 1
        doc["calls"] = {k: {"count": v["count"], "by_status": dict(v["by_status"]), "sides": dict(v["sides"])}
                        for k, v in sorted(calls.items())}

        if "exit_events" in have:
            ev = list(con.execute("SELECT family, status FROM exit_events WHERE position_id IN "
                                  "(SELECT id FROM positions WHERE session_date=?)", (day,)))
            doc["exit_events"] = {"by_family": dict(Counter(f or "?" for f, _ in ev)),
                                  "by_status": dict(Counter(s or "?" for _, s in ev))}
        dq = {"restarts": max(0, len(doc["runs"]) - 1)}
        if "candles_1m" in have:
            n_inst, n_bars, n_min = con.execute(
                "SELECT count(DISTINCT instrument_key), count(*), count(DISTINCT start_ist) FROM candles_1m "
                "WHERE start_ist >= ? AND start_ist < ?", day_args("candles_1m", day)).fetchone()
            per_min = [n for (n,) in con.execute(
                "SELECT count(*) FROM candles_1m WHERE start_ist >= ? AND start_ist < ? GROUP BY start_ist",
                day_args("candles_1m", day))]
            thin = sum(1 for n in per_min if n_inst and n < 0.5 * n_inst)
            dq.update(instruments_with_bars=n_inst, bars=n_bars, minutes_with_bars=n_min, thin_minutes=thin)
        if "news_items" in have:
            dq["news_items"] = con.execute("SELECT count(*) FROM news_items WHERE substr(received_utc,1,10)=?",
                                           (day,)).fetchone()[0]
        doc["data_quality"] = dq
        doc["source_counts"] = source_counts(con, day)
    finally:
        con.close()
    doc["core"] = _core(core_db_path, day)
    return doc


def _core(core_db_path, day):
    if not core_db_path or not Path(core_db_path).is_file():
        return {"connected": False}
    con = connect_ro(core_db_path)
    try:
        have = _tables(con)
        out = {"connected": True, "positions": [], "candidates": 0, "eligible": 0, "verdicts": {}}
        if "core_positions" in have:
            for pid, state, payload in con.execute("SELECT id, state, payload FROM core_positions ORDER BY rowid"):
                p = json.loads(payload or "{}")
                touched = {p.get("entry_session"), p.get("carry_session"), str(p.get("exit_time") or "")[:10]}
                if day in touched:
                    out["positions"].append(dict(_pick(p, CORE_FIELDS), id=pid, state=state))
        if "core_candidates" in have:
            verdicts = Counter()
            for (payload,) in con.execute("SELECT payload FROM core_candidates WHERE session=?", (day,)):
                c = json.loads(payload or "{}")
                out["candidates"] += 1
                out["eligible"] += 1 if c.get("eligible") else 0
                v = c.get("selection_verdict")
                verdicts[str(v.get("verdict") if isinstance(v, dict) else v)] += 1 if v is not None else 0
            out["verdicts"] = {k: n for k, n in verdicts.items() if n}
        return out
    finally:
        con.close()


# -- files, index, verification ---------------------------------------------------------------------------------
def _canon(doc):
    return json.dumps({k: v for k, v in doc.items() if k not in ("generated_at", "supersedes")}, sort_keys=True,
                      default=str, separators=(",", ":"))


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def read_index(learn_dir):
    p = Path(learn_dir) / INDEX
    if not p.is_file():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def latest_entry(learn_dir, day):
    rows = [r for r in read_index(learn_dir) if r.get("session") == day]
    return rows[-1] if rows else None


def latest_file(learn_dir, day):
    e = latest_entry(learn_dir, day)
    return Path(learn_dir) / e["file"] if e else None


def verify(db_path, path, tables=None):
    """ok only if the file matches its index SHA-256 and the database still holds the recorded row counts for
    `tables` (default: every counted table)."""
    path = Path(path)
    problems = []
    if not path.is_file():
        return {"ok": False, "problems": ["missing " + str(path)]}
    entry = next((r for r in reversed(read_index(path.parent)) if r.get("file") == path.name), None)
    if entry is None:
        problems.append("not in index")
    elif _sha(path) != entry.get("sha256"):
        problems.append("checksum mismatch")
    try:
        doc = json.loads(path.read_text())
    except ValueError:
        return {"ok": False, "problems": problems + ["unreadable JSON"]}
    want = doc.get("source_counts") or {}
    con = connect_ro(db_path)
    try:
        now = source_counts(con, doc.get("session"), tuple(tables or want.keys()))
    finally:
        con.close()
    for t, n in now.items():
        if want.get(t) != n:
            problems.append("%s rows: learn %s, database %s" % (t, want.get(t), n))
    return {"ok": not problems, "problems": problems}


def learn_session(db_path, core_db_path, learn_dir, day, now=None):
    """Write (or keep) the learn file for one session; returns its path. Never rewrites an existing file."""
    learn_dir = Path(learn_dir)
    learn_dir.mkdir(parents=True, exist_ok=True)
    doc = build_learn(db_path, core_db_path, day)
    prev = latest_file(learn_dir, day)
    if prev is not None and prev.is_file():
        try:
            same = _canon(json.loads(prev.read_text())) == _canon(doc)
        except ValueError:
            same = False
        if same and verify(db_path, prev)["ok"]:
            return prev
        try:
            old = json.loads(prev.read_text()).get("source_counts") or {}
        except ValueError:
            old = {}
        new = doc.get("source_counts") or {}
        if any(isinstance(old.get(t), int) and isinstance(new.get(t), int) and new[t] < old[t] for t in old):
            return prev        # raw rows were pruned (or lost): a poorer version never supersedes the learned one
    versions = [r for r in read_index(learn_dir) if r.get("session") == day]
    name = "%s.json" % day if not versions else "%s.v%d.json" % (day, len(versions) + 1)
    doc["generated_at"] = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    if prev is not None:
        doc["supersedes"] = prev.name
    out = learn_dir / name
    tmp = learn_dir / (name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True, default=str))
    with open(tmp, "rb") as f:
        os.fsync(f.fileno())
    os.replace(tmp, out)
    entry = {"session": day, "file": name, "sha256": _sha(out), "bytes": out.stat().st_size,
             "generated_at": doc["generated_at"], "supersedes": doc.get("supersedes"), "learn_id": LEARN_ID}
    with open(learn_dir / INDEX, "a") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return out


def sessions_in(db_path):
    con = connect_ro(db_path)
    try:
        have = _tables(con)
        days = set()
        for t in ("positions", "calls", "funnel"):
            if t in have:
                days |= {d for (d,) in con.execute("SELECT DISTINCT session_date FROM %s" % t) if d}
        return sorted(days)
    finally:
        con.close()


def learn_all(db_path, core_db_path, learn_dir, days=None):
    """Learn every session in the ledger (or `days`). Returns {day: file name or error}."""
    out = {}
    for d in (sessions_in(db_path) if days is None else days):   # [] means nothing to learn, never "all"
        try:
            out[d] = learn_session(db_path, core_db_path, learn_dir, d).name
        except Exception as e:      # one bad day never blocks the others; it is reported and never pruned
            out[d] = "ERROR %s: %s" % (type(e).__name__, e)
    return out


def export_zip(learn_dir):
    """Every learn file + the index (and nightly reports), as one zip, for download to the Mac. No ledgers."""
    learn_dir = Path(learn_dir)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if not (learn_dir / INDEX).is_file():
            z.writestr("learn/" + INDEX, "")
        if learn_dir.is_dir():
            for f in sorted(learn_dir.rglob("*")):
                if f.is_file() and f.suffix in (".json", ".jsonl") and not f.name.endswith(".tmp"):
                    z.write(f, "learn/" + f.relative_to(learn_dir).as_posix())
        z.writestr("learn/README.txt", "QuantTrade Native learn history (DAILY_LEARN_V1). One JSON per session; "
                   "index.jsonl lists every version with its SHA-256. Paper research only; not investment advice.\n")
    return buf.getvalue()
