"""Freeze epoch 2026-10-22: full-precision exit audit, per-member desk locking, quote service, bounded book capture."""
import gzip
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.bookcap import BookCapture  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests.test_engine import MAIN  # noqa: E402
from tests.test_review_p1 import D, at, open_long  # noqa: E402
from tests.test_tr60 import B, bk, runner  # noqa: E402


class PreciseAudit(unittest.TestCase):
    def test_causal_exit_keeps_microseconds_and_trade_after_cutoff(self):
        r = runner(B)
        _, (p,) = open_long(r)
        sig = at(10, 2) + timedelta(microseconds=418597)
        r.on_book("AAA", bk(105.0, sig, 100, 900, ltt=at(10, 1, 50)), sig, "x")
        r.on_quote("AAA", bk(104.9, sig + timedelta(milliseconds=5), 500, 500, ltt=sig + timedelta(microseconds=403)), [], "x", 90)
        a = p["exit_audit"]
        self.assertEqual(a["cutoff"], sig.isoformat())
        self.assertGreater(a["exit_trade_time"], a["cutoff"])                  # proven at microsecond precision
        self.assertEqual(p["exit_trade_time"], (sig).replace(microsecond=0).isoformat())   # friendly display rounds


def desk(rulesets):
    members = [{"symbol": s, "instrument_key": "NSE_EQ|" + s, "isin": s, "core": True} for s in ("AAA", "BBB", "CCC")]
    return Desk(SimpleNamespace(paper_fallback_qty=100, stale_after_s=90.0), Ledger(":memory:"), members, rulesets, D,
                provider_label="test", known_fields=known_fields())


class Locking(unittest.TestCase):
    def test_feed_thread_can_run_between_members_during_a_boundary(self):
        d = desk([MAIN])
        for s in ("AAA", "BBB", "CCC"):
            d.on_quote({"key": "NSE_EQ|" + s, "ltp": 100.0, "ltt": at(10, 0, 30), "recv": at(10, 0, 30), "vtt": 10, "i1": []})
        got = []
        import qtn.desk as desk_mod
        real = desk_mod.build_snapshot

        def slow(*a, **k):
            time.sleep(0.15)                                  # a slow member evaluation
            return real(*a, **k)
        desk_mod.build_snapshot = slow
        try:
            th = threading.Thread(target=lambda: d.evaluate_boundary(at(10, 1), True, at(10, 1, 3)))
            th.start()
            time.sleep(0.05)
            t0 = time.monotonic()
            d.on_quote({"key": "NSE_EQ|AAA", "ltp": 100.5, "ltt": at(10, 1, 4), "recv": at(10, 1, 4), "vtt": 20, "i1": []})
            got.append(time.monotonic() - t0)
            th.join()
        finally:
            desk_mod.build_snapshot = real
        self.assertLess(got[0], 0.3)                          # waited at most ~one member, not the whole boundary (0.45 s)
        lat = d.latency()
        self.assertGreaterEqual(lat["member_lock_ms"]["max"], 140)
        self.assertEqual(lat["boundary_ms"]["n"], 1)


class QuoteService(unittest.TestCase):
    def test_bounded_snapshot_with_unknown_and_unmapped(self):
        d = desk([MAIN])
        d.on_quote({"key": "NSE_EQ|AAA", "ltp": 101.0, "ltt": at(10, 0, 1), "recv": at(10, 0, 2), "vtt": 5, "tbq": 10, "tsq": 30, "i1": []})
        snap = d.quote_snapshot(["AAA", "BBB", "ZZZ"])["quotes"]
        self.assertEqual(snap["AAA"]["status"], "OK")
        self.assertEqual((snap["AAA"]["ltp"], snap["AAA"]["tsq"]), (101.0, 30))
        self.assertEqual(snap["BBB"]["status"], "UNKNOWN")
        self.assertEqual(snap["ZZZ"]["status"], "UNMAPPED")
        self.assertEqual(len(d.quote_snapshot(["AAA"] * 500)["quotes"]), 1)
        self.assertLessEqual(d.quote_snapshot([str(i) for i in range(500)])["limit"], 200)


class BookEvidence(unittest.TestCase):
    def test_writes_hourly_gzip_and_stops_on_budget(self):
        tmp = Path(tempfile.mkdtemp())
        cap = BookCapture(tmp, max_day_mb=0.0001, max_total_mb=2048, min_free_gb=0)    # ~100-byte daily cap
        q = {"key": "NSE_EQ|AAA", "ltp": 1.0, "ltt": at(10, 0), "recv": at(10, 0, 1), "tbq": 1, "tsq": 2, "vtt": 3}
        for i in range(50):
            cap.offer("AAA", dict(q, recv=at(10, 0, 1) + timedelta(seconds=i)))
        for _ in range(100):
            if cap.q.empty():
                break
            time.sleep(0.02)
        time.sleep(0.1)
        f = tmp / D.isoformat() / "10.jsonl.gz"
        rows = gzip.open(f, "rt").read().splitlines()
        self.assertGreaterEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0])["s"], "AAA")
        self.assertEqual(cap.stats["state"], "DAY_BUDGET_EXHAUSTED")
        self.assertGreater(cap.stats["dropped_budget"], 0)
        m = cap.manifest(D.isoformat())
        self.assertEqual(m["files"][0]["name"], "10.jsonl.gz")


if __name__ == "__main__":
    unittest.main()
