"""Read-only operational checklist for both paper apps: disk, feed freshness, valuation coverage, archive backup.

Usage: python3 tools/ops_check.py [--backup-copy /Volumes/X/evidence_learning_archive_2026-10-27.sqlite3] [--verify-sha]
Opens every DB read-only, writes nothing, starts or stops nothing. Missing evidence is UNKNOWN / WAITING, never OK.
Exit code: 0 all OK (or market closed), 1 any WARN/STALE/UNKNOWN/INCOMPLETE/SINGLE COPY, 2 any CRITICAL.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from qtn.timeutil import IST  # noqa: E402

CHARTINK = ROOT.parent / "chrome_capture_test"
NATIVE_DB = ROOT / "data" / "quanttrade_next.sqlite3"
CHARTINK_DB = CHARTINK / "quanttrade_evidence.sqlite3"
ARCHIVE = CHARTINK / "archive" / "evidence_learning_archive_2026-10-27.sqlite3"
ARCHIVE_SHA256 = "121c02ed87bfe2fb6f1b43a8cd6e6557c449f3cbde1ff5f5406d9910592315db"
WARN_GB, CRITICAL_GB = 20, 10          # same thresholds as chrome_capture_test/storage_policy.json
STALE_S, VALUED_WITHIN_S = 120, 120


def _ro(path):
    return sqlite3.connect("file:%s?mode=ro" % Path(path).resolve(), uri=True, timeout=5)


def _size(p):
    p = Path(p)
    return p.stat().st_size if p.exists() else None


def in_market(now):
    return now.weekday() < 5 and now.replace(hour=9, minute=15, second=0, microsecond=0) <= now <= \
        now.replace(hour=15, minute=30, second=0, microsecond=0)


def disk(disk_usage=shutil.disk_usage, path="/"):
    try:
        free = disk_usage(path).free / 1024 ** 3
    except OSError as e:
        return dict(status="UNKNOWN", detail=str(e))
    st = "CRITICAL" if free < CRITICAL_GB else "WARN" if free < WARN_GB else "OK"
    files = {name: dict(db=_size(p), wal=_size(str(p) + "-wal")) for name, p in
             (("native", NATIVE_DB), ("chartink_live", CHARTINK_DB), ("archive", ARCHIVE))}
    return dict(status=st, free_gb=round(free, 1), files_bytes=files)


def native_feed(db_path, now, api=None):
    """Running app: its own feed_state. Otherwise the newest stored 1m candle."""
    if api is not None:
        fs, h = api.get("feed_state"), api.get("feed_health") or {}
        st = "OK" if fs == "LIVE" else "STALE" if fs == "DATA STALE" else "MARKET CLOSED" if fs == "SESSION CLOSED" else fs
        return dict(status=st, source="running app /api/status", feed_state=fs, reconnects=h.get("reconnects"),
                    longest_gap_s=h.get("longest_gap_s"), last_quote_recv_utc=h.get("last_quote_recv_utc"))
    if not Path(db_path).exists():
        return dict(status="UNKNOWN", detail="native DB not found and app not running")
    try:
        with _ro(db_path) as db:
            last = db.execute("SELECT MAX(start_ist) FROM candles_1m").fetchone()[0]
    except sqlite3.Error as e:
        return dict(status="UNKNOWN", detail=str(e))
    if not last:
        return dict(status="UNKNOWN", detail="no candles stored")
    age = (now - datetime.fromisoformat(last)).total_seconds()
    if not in_market(now):
        return dict(status="MARKET CLOSED", source="stored candles", last_candle=last)
    return dict(status="OK" if age <= STALE_S else "STALE", source="stored candles (app not running)",
                last_candle=last, age_s=round(age))


def chartink_feed(db_path, now):
    if not Path(db_path).exists():
        return dict(status="WAITING FOR FIRST CAPTURE")
    try:
        with _ro(db_path) as db:
            last = db.execute("SELECT captured_at_utc FROM browser_snapshots ORDER BY rowid DESC LIMIT 1").fetchone()
    except sqlite3.Error as e:
        return dict(status="UNKNOWN", detail=str(e))
    if not last:
        return dict(status="WAITING FOR FIRST CAPTURE")
    age = (now - datetime.fromisoformat(last[0])).total_seconds()
    if not in_market(now):
        return dict(status="MARKET CLOSED", last_capture_utc=last[0])
    return dict(status="OK" if age <= 3 * 60 else "STALE", last_capture_utc=last[0], age_s=round(age))


def valuation(db_path, now):
    """Open paper positions today with a non-stale quote valued within VALUED_WITHIN_S."""
    if not Path(db_path).exists():
        return dict(status="UNKNOWN", detail="native DB not found")
    try:
        with _ro(db_path) as db:
            rows = [json.loads(p) for (p,) in db.execute(
                "SELECT payload_json FROM positions WHERE session_date=?", (now.date().isoformat(),))]
    except sqlite3.Error as e:
        return dict(status="UNKNOWN", detail=str(e))
    open_ = [p for p in rows if p.get("paper_state") != "EXITED"]
    if not open_:
        return dict(status="NO OPEN POSITIONS", open=0, valued=0)

    def fresh(p):
        t = p.get("valuation_time")
        return bool(t) and not p.get("quote_stale") and (now - datetime.fromisoformat(t)).total_seconds() <= VALUED_WITHIN_S
    valued = sum(fresh(p) for p in open_)
    if not in_market(now):
        return dict(status="MARKET CLOSED", open=len(open_), valued=valued)
    return dict(status="OK" if valued == len(open_) else "INCOMPLETE", open=len(open_), valued=valued,
                coverage_pct=round(100 * valued / len(open_), 1))


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(8 << 20):
            h.update(b)
    return h.hexdigest()


def archive_backup(archive, copy=None, timemachine=True, verify_sha=False, expected_sha=None):
    out = dict(archive_bytes=_size(archive))
    if timemachine:
        try:
            r = subprocess.run(["tmutil", "destinationinfo"], capture_output=True, text=True, timeout=10)
            out["time_machine"] = "configured" if "Name" in r.stdout else "no destination"
        except (OSError, subprocess.SubprocessError):
            out["time_machine"] = "UNKNOWN"
    if copy is None:
        out["status"] = "SINGLE COPY"
        out["detail"] = "no backup copy given (--backup-copy); the archive is a single point of failure"
        return out
    copy = Path(copy)
    if not copy.exists() or _size(copy) != out["archive_bytes"]:
        out["status"] = "COPY MISMATCH"
        out["detail"] = "copy missing or size differs"
        return out
    if verify_sha:
        want = expected_sha or _sha(archive)
        out["status"] = "BACKED UP (sha256 verified)" if _sha(copy) == want else "COPY MISMATCH"
    else:
        out["status"] = "COPY PRESENT (size only)"
    return out


def _api():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8788/api/status", timeout=2) as r:
            return json.loads(r.read())
    except Exception:
        return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--backup-copy")
    ap.add_argument("--verify-sha", action="store_true", help="hash archive copy (~30 s per 10 GB)")
    a = ap.parse_args(argv)
    now = datetime.now(IST)
    checks = dict(
        disk=disk(),
        native_feed=native_feed(NATIVE_DB, now, api=_api()),
        chartink_feed=chartink_feed(CHARTINK_DB, now),
        valuation_coverage=valuation(NATIVE_DB, now),
        archive_backup=archive_backup(ARCHIVE, a.backup_copy, verify_sha=a.verify_sha, expected_sha=ARCHIVE_SHA256))
    for name, c in checks.items():
        print("%-20s %-28s %s" % (name, c["status"], json.dumps({k: v for k, v in c.items() if k != "status"})))
    print("PAPER ONLY. This checklist reports storage/feed/valuation health; it says nothing about strategy quality.")
    states = {c["status"] for c in checks.values()}
    return 2 if "CRITICAL" in states else 0 if states <= {"OK", "MARKET CLOSED", "NO OPEN POSITIONS",
                                                         "BACKED UP (sha256 verified)"} else 1


if __name__ == "__main__":
    sys.exit(main())
