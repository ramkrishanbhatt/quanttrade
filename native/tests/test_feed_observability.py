"""Feed and storage observability (2026-10-27 review). feed_health.max_skew_s reported 1,477,559,364 s because a
placeholder exchange last-trade time (~1980) was treated as real. Unknown timestamps must never become skew. The
11:21-11:48 IST universe-wide gap left no log line: reconnects, in-session gaps and commit failures must be recorded."""
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import proto  # noqa: E402
from qtn.feed import FeedClient  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

RECV = datetime(2026, 10, 27, 11, 0, 0, tzinfo=IST)


def ms(t):
    return int(t.timestamp() * 1000)


def frame(key, ltt_ms, ltp=100.0):
    return proto.encode_full_feed_response(key, ltp, ltt_ms, 1000, 100.0, 99.0)


class Client:
    cfg = None


def feed():
    got = []
    f = FeedClient(Client(), ["A", "B"], got.append)
    return f, got


class Skew(unittest.TestCase):
    def test_real_skew_measured(self):
        f, got = feed()
        f._handle(frame("A", ms(RECV - timedelta(seconds=2))), recv=RECV)
        self.assertEqual(f.health["max_skew_s"], 2.0)
        self.assertEqual(f.health["quotes_accepted"], 1)

    def test_placeholder_ltt_is_unknown_not_skew(self):
        f, got = feed()
        f._handle(frame("A", 315532800000), recv=RECV)          # 1980-01-01 placeholder
        self.assertIsNone(f.health["max_skew_s"])
        self.assertEqual(f.health["ltt_unknown"], 1)
        self.assertEqual(len(got), 1)                            # the quote itself is still delivered

    def test_future_ltt_not_negative_skew(self):
        f, got = feed()
        f._handle(frame("A", ms(RECV + timedelta(seconds=30))), recv=RECV)
        self.assertIsNone(f.health["max_skew_s"])
        self.assertEqual(f.health["ltt_future"], 1)

    def test_previous_day_trade_is_unknown(self):
        f, got = feed()
        f._handle(frame("A", ms(RECV - timedelta(days=1))), recv=RECV)
        self.assertIsNone(f.health["max_skew_s"])
        self.assertEqual(f.health["ltt_unknown"], 1)


class Gaps(unittest.TestCase):
    def test_in_session_gap_recorded_and_logged(self):
        f, got = feed()
        f._handle(frame("A", ms(RECV)), recv=RECV)
        later = RECV + timedelta(minutes=27)
        with self.assertLogs("qtn.feed", level="WARNING") as cm:
            f._handle(frame("B", ms(later)), recv=later)
        self.assertEqual(f.health["longest_gap_s"], 27 * 60)
        self.assertEqual(f.health["gaps"][-1]["seconds"], 27 * 60)
        self.assertIn("gap", cm.output[0])

    def test_short_spacing_and_after_hours_are_not_gaps(self):
        f, got = feed()
        f._handle(frame("A", ms(RECV)), recv=RECV)
        f._handle(frame("B", ms(RECV + timedelta(seconds=20))), recv=RECV + timedelta(seconds=20))
        night = datetime(2026, 10, 27, 20, 0, tzinfo=IST)
        f._handle(frame("A", ms(night)), recv=night)
        self.assertEqual(f.health["gaps"], [])

    def test_duplicate_frame_not_a_message(self):
        f, got = feed()
        b = frame("A", ms(RECV))
        f._handle(b, recv=RECV)
        f._handle(b, recv=RECV)
        self.assertEqual((f.health["messages"], f.health["duplicates"]), (1, 1))


class CommitFailures(unittest.TestCase):
    def test_commit_failure_counted(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(Path(d) / "t.sqlite3")

            def body(db):
                raise sqlite3.OperationalError("database or disk is full")
            with self.assertLogs("qtn.ledger", level="ERROR"):
                with self.assertRaises(sqlite3.OperationalError):
                    led.tx(body)
            self.assertEqual(led.health["commit_failures"], 1)
            self.assertIn("disk is full", led.health["last_commit_error"])
            led.tx(lambda db: db.execute("INSERT INTO meta VALUES('ok','1')"))
            self.assertEqual(led.health["commit_failures"], 1)


if __name__ == "__main__":
    unittest.main()
