"""Read-only operational checklist (2026-10-28): disk, feed freshness, valuation coverage, archive backup.
Missing or unreadable evidence is UNKNOWN / WAITING, never OK; a single archive copy is reported as such."""
import json
import sqlite3
import sys
import tempfile
import unittest
from collections import namedtuple
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import ops_check as oc  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

DU = namedtuple("DU", "total used free")
GB = 1024 ** 3
NOW = datetime(2026, 10, 28, 11, 0, tzinfo=IST)


def native_db(path, positions=(), last_candle="2026-10-28T10:59:00+05:30"):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE candles_1m(instrument_key TEXT,start_ist TEXT,o,h,l,c,v,source)")
    db.execute("CREATE TABLE positions(id TEXT PRIMARY KEY,strategy TEXT,session_date TEXT,symbol TEXT,side TEXT,"
               "rules_version TEXT,state TEXT,payload_json TEXT,updated_utc TEXT)")
    if last_candle:
        db.execute("INSERT INTO candles_1m VALUES('K',?,1,1,1,1,1,'ws')", (last_candle,))
    for i, (state, valued, stale) in enumerate(positions):
        p = dict(paper_state=state, valuation_time=valued, quote_stale=stale, ltp=100.0)
        db.execute("INSERT INTO positions VALUES(?,?,?,?,?,?,?,?,?)",
                   ("P%d" % i, "native_v1", "2026-10-28", "S%d" % i, "long", "v", state, json.dumps(p), ""))
    db.commit()
    db.close()


class Disk(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(oc.disk(lambda p: DU(500 * GB, 100 * GB, 89 * GB))["status"], "OK")
        self.assertEqual(oc.disk(lambda p: DU(500 * GB, 485 * GB, 15 * GB))["status"], "WARN")
        self.assertEqual(oc.disk(lambda p: DU(500 * GB, 495 * GB, 5 * GB))["status"], "CRITICAL")

    def test_unreadable_is_unknown(self):
        def broken(p):
            raise OSError("x")
        self.assertEqual(oc.disk(broken)["status"], "UNKNOWN")


class Feed(unittest.TestCase):
    def test_missing_db_is_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(oc.native_feed(Path(d) / "none.sqlite3", NOW, api=None)["status"], "UNKNOWN")

    def test_fresh_and_stale_in_session(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "n.sqlite3"
            native_db(p)
            self.assertEqual(oc.native_feed(p, NOW, api=None)["status"], "OK")
            native_db(Path(d) / "s.sqlite3", last_candle="2026-10-28T10:40:00+05:30")
            self.assertEqual(oc.native_feed(Path(d) / "s.sqlite3", NOW, api=None)["status"], "STALE")

    def test_after_hours_is_market_closed_not_stale(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "n.sqlite3"
            native_db(p, last_candle="2026-10-28T15:29:00+05:30")
            night = datetime(2026, 10, 28, 20, 0, tzinfo=IST)
            self.assertEqual(oc.native_feed(p, night, api=None)["status"], "MARKET CLOSED")

    def test_running_app_state_is_used(self):
        api = {"feed_state": "DATA STALE", "feed_health": {"reconnects": 3, "longest_gap_s": 1620}}
        r = oc.native_feed(Path("/nonexistent"), NOW, api=api)
        self.assertEqual((r["status"], r["reconnects"], r["longest_gap_s"]), ("STALE", 3, 1620))

    def test_chartink_waiting_without_db(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(oc.chartink_feed(Path(d) / "none.sqlite3", NOW)["status"], "WAITING FOR FIRST CAPTURE")


class Valuation(unittest.TestCase):
    def test_coverage_counts_fresh_unstale_quotes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "n.sqlite3"
            native_db(p, positions=[("OPEN", "2026-10-28T10:59:30+05:30", False),
                                    ("OPEN", "2026-10-28T10:30:00+05:30", False),
                                    ("OPEN", "2026-10-28T10:59:50+05:30", True),
                                    ("EXITED", None, True)])
            r = oc.valuation(p, NOW)
            self.assertEqual((r["open"], r["valued"], r["status"]), (3, 1, "INCOMPLETE"))

    def test_no_open_positions(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "n.sqlite3"
            native_db(p)
            self.assertEqual(oc.valuation(p, NOW)["status"], "NO OPEN POSITIONS")


class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.archive = self.d / "a.sqlite3"
        self.archive.write_bytes(b"x" * 100)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_copy_is_single_point_of_failure(self):
        self.assertEqual(oc.archive_backup(self.archive, None, timemachine=False)["status"], "SINGLE COPY")

    def test_size_mismatch_not_verified(self):
        c = self.d / "copy.sqlite3"
        c.write_bytes(b"x" * 99)
        self.assertEqual(oc.archive_backup(self.archive, c, timemachine=False)["status"], "COPY MISMATCH")

    def test_matching_copy_by_hash(self):
        c = self.d / "copy.sqlite3"
        c.write_bytes(b"x" * 100)
        r = oc.archive_backup(self.archive, c, timemachine=False, verify_sha=True)
        self.assertEqual(r["status"], "BACKED UP (sha256 verified)")

    def test_size_only_match_is_labelled(self):
        c = self.d / "copy.sqlite3"
        c.write_bytes(b"x" * 100)
        self.assertEqual(oc.archive_backup(self.archive, c, timemachine=False)["status"], "COPY PRESENT (size only)")


if __name__ == "__main__":
    unittest.main()
