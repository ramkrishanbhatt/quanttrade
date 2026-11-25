"""Freeze epoch 2026-10-22: Chartink C0/C1/C2 (Upstox price bridge, trend exit, credit merge). Legacy v20.0/v20.1 unchanged."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import alert_first_strategy as af
import paper_bridge as pb
from architecture_strategy import advance

ROOT = Path(__file__).resolve().parent
C0 = json.loads((ROOT / "rules_staging" / "rules_c0_price_coverage.json").read_text())
C1 = json.loads((ROOT / "rules_staging" / "rules_c1_trend_exit.json").read_text())
C2 = json.loads((ROOT / "rules_staging" / "rules_c2_trend_exit_credit_merge.json").read_text())
V201 = json.loads((ROOT / "rules_shadow.json").read_text())
OBS = "2026-10-22T05:45:45+00:00"           # 11:15:45 IST capture
FETCH = "2026-10-22T05:46:30+00:00"


def q(ltp=2255.0, ltt="2026-10-22T11:16:01+05:30", recv="2026-10-22T11:16:01.200000+05:30", tbq=500, tsq=500, status="OK"):
    return {"status": status, "ltp": ltp, "ltt": ltt, "recv": recv, "tbq": tbq, "tsq": tsq, "instrument_key": "NSE_EQ|X"}


class Identity(unittest.TestCase):
    def test_single_factor_chain(self):
        diff = lambda a, b: {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
        self.assertEqual(diff(V201, C0), {"price_bridge", "version", "effective_from_session", "purpose"})
        self.assertEqual(diff(C0, C1), {"architecture", "book_exit", "technical_invalidation", "version", "purpose"})
        self.assertEqual(diff(C1, C2), {"alert_first", "version", "purpose"})
        self.assertEqual(diff(C1["alert_first"], C2["alert_first"]), {"correlated_credit_groups"})
        self.assertTrue(C0["shadow"] and C1["shadow"] and C2["shadow"])
        self.assertNotIn("price_bridge", V201)


class Bridge(unittest.TestCase):
    def test_price_must_trade_after_the_capture_and_be_fresh(self):
        p, prov = pb.eligible_price(q(), OBS, FETCH)
        self.assertEqual((p, prov["source"]), (2255.0, "UPSTOX_BRIDGE"))
        self.assertIsNone(pb.eligible_price(q(ltt="2026-10-22T11:15:40+05:30"), OBS, FETCH)[0])   # before capture
        self.assertIsNone(pb.eligible_price(q(ltt="2026-10-22T11:15:45+05:30"), OBS, FETCH)[0])   # equal is not after
        self.assertIsNone(pb.eligible_price(q(ltt="2026-10-22T11:16:01+05:30"), OBS, "2026-10-22T05:48:30+00:00")[0])  # 149 s old
        self.assertIsNone(pb.eligible_price(q(status="UNKNOWN"), OBS, FETCH)[0])
        self.assertIsNone(pb.eligible_price(None, OBS, FETCH)[0])

    def test_book_exit_strictly_above_60_fresh_and_post_entry(self):
        entry = "2026-10-22T05:40:00+00:00"
        self.assertIsNone(pb.book_signal(q(tbq=400, tsq=600, recv="2026-10-22T11:16:28+05:30"), "long", FETCH, entry)[1])   # exactly 60
        s, rec = pb.book_signal(q(tbq=399, tsq=601, recv="2026-10-22T11:16:28+05:30"), "long", FETCH, entry)
        self.assertTrue(rec and rec["family"].startswith("BOOK REVERSAL"))
        self.assertTrue(pb.book_signal(q(tbq=610, tsq=390, recv="2026-10-22T11:16:28+05:30"), "short", FETCH, entry)[1])
        self.assertIsNone(pb.book_signal(q(tbq=1, tsq=999, recv="2026-10-22T11:16:20+05:30"), "long", FETCH, entry)[1])   # 10 s old
        self.assertIsNone(pb.book_signal(q(tbq=1, tsq=999, recv="2026-10-22T11:09:00+05:30"), "long", FETCH, entry)[1])   # pre-entry
        self.assertIsNone(pb.book_signal(q(tbq=None, tsq=999), "long", FETCH, entry)[1])
        self.assertIsNone(pb.book_signal(q(tbq=0, tsq=0), "long", FETCH, entry)[1])

    def test_fetch_failure_returns_nothing(self):
        pb._cache.update(key=None)
        with patch.object(pb.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertEqual(pb.fetch(["X"]), {})
        self.assertGreaterEqual(pb._cache["stats"]["failures"], 1)


class TrendExit(unittest.TestCase):
    def call(self):
        return dict(side="long", entry_ltp=100.0, entry_time="2026-10-22T04:30:00+00:00", initial_stop=98.0, trailing_stop=98.0,
                    trailing_history=[dict(observed_at_utc="2026-10-22T04:30:00+00:00", trail_stop=98.0)],
                    target1=103.2, target2=106.8, exit_families=["RISK-OFF / LONG EXIT STATE"], mfe_pct=0, mae_pct=0)

    def test_no_t2_liquidation_and_monotonic_1atr_trail(self):
        c = advance(self.call(), 107.0, "2026-10-22T05:00:00+00:00", {"15m vwap": "105", "15m avg true range": "1"}, [], C1["architecture"])
        self.assertFalse(c.get("return_frozen"))                            # T2 106.8 touched: milestone only
        self.assertEqual(c["trailing_stop"], 104.0)                         # 105 - 1.0 x 1 after 09:30
        c2 = advance(c, 107.5, "2026-10-22T05:01:00+00:00", {"15m vwap": "104", "15m avg true range": "1"}, [], C1["architecture"])
        self.assertEqual(c2["trailing_stop"], 104.0)                        # never loosens
        c3 = advance(c2, 103.9, "2026-10-22T05:02:00+00:00", {}, [], C1["architecture"])
        self.assertTrue(c3["return_frozen"])
        legacy = advance(self.call(), 107.0, "2026-10-22T05:00:00+00:00", {"15m vwap": "105", "15m avg true range": "1"}, [], V201["architecture"])
        self.assertTrue(legacy.get("return_frozen"))                        # v20.1 still liquidates at T2

    def test_before_0930_uses_parent_multiple(self):
        c = advance(self.call(), 100.5, "2026-10-22T03:55:00+00:00", {"15m vwap": "101", "15m avg true range": "1"}, [], C1["architecture"])
        self.assertEqual(c["trailing_stop"], 99.2)                          # 09:25: parent 1.8 x ATR (not 1.0)
        c = advance(self.call(), 101.0, "2026-10-22T03:55:00+00:00", {"15m vwap": "101", "15m avg true range": "1"}, [], C1["architecture"])
        self.assertEqual(c["trailing_stop"], 100.0)                         # +1% MFE arms breakeven (parent protection kept)


class MankindStyleRun(unittest.TestCase):
    """End-to-end: pending cover-exit with no Chartink row books ONLY on an Upstox trade after the capture."""
    def run_engine(self, cfg, bridge_quote):
        tmp = Path(tempfile.mkdtemp()) / "t.db"
        db = sqlite3.connect(tmp)
        digest = __import__("hashlib").sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()
        call = dict(symbol="MANKIND", side="short", entry_ltp=2237.2, entry_time="2026-10-22T05:15:42+00:00", initial_stop=2261.488,
                    trailing_stop=2261.488, trailing_history=[], exit_families=["SHORT EXIT (COVER EXIT)"], return_frozen=False,
                    last_observed_capture="2026-10-22T05:15:42+00:00", mfe_pct=0, mae_pct=0, target1=2200, target2=2150,
                    exit_alert=dict(family="SHORT EXIT (COVER EXIT)", triggered="2026-10-22T05:45:00+00:00",
                                    first_captured="2026-10-22T05:45:43+00:00", processed_at="2026-10-22T05:45:45+00:00"),
                    lifecycle_status="EXIT PENDING QUOTE — EXIT ALERT SHORT EXIT (COVER EXIT)")
        db.execute("CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT NOT NULL,PRIMARY KEY(session,hash,side,symbol))")
        db.execute("INSERT INTO architecture_calls VALUES(?,?,?,?,?)", ("2026-10-22", digest, "short", "MANKIND", json.dumps(call)))
        pb._cache.update(key=None)
        with patch.object(af, "alerts", return_value={}), patch.object(af, "captured_news", return_value=[]), \
                patch.object(af, "session_valid", return_value=True), \
                patch.object(pb, "fetch", return_value={"MANKIND": bridge_quote, "__fetched_utc": "2026-10-22T05:46:30+00:00"}):
            calls, _d, _g, _w = af.run(db, {}, "2026-10-22T05:46:20+00:00", "", cfg)
        return next(c for c in calls if c["symbol"] == "MANKIND")

    def test_books_on_first_post_capture_bridge_trade(self):
        c = self.run_engine(C0, q(ltp=2255.0, ltt="2026-10-22T11:16:25+05:30"))
        self.assertTrue(c["return_frozen"])
        self.assertEqual(c["exit_signal_ltp"], 2255.0)
        self.assertEqual(c["price_source"], "UPSTOX_BRIDGE")
        self.assertEqual(c["bridge_quote"]["ltt"], "2026-10-22T11:16:25+05:30")
        self.assertEqual(c["exit_alert"]["triggered"], "2026-10-22T05:45:00+00:00")       # signal time kept; not an 11:15 fill
        self.assertLess(c["gain_since_entry_pct"], 0)                                        # loss booked honestly

    def test_old_trade_keeps_it_pending(self):
        c = self.run_engine(C0, q(ltp=2255.0, ltt="2026-10-22T11:16:10+05:30"))         # before this capture (05:46:20Z)
        self.assertFalse(c["return_frozen"])
        self.assertIn("PENDING", c["lifecycle_status"])

    def test_legacy_v201_never_uses_the_bridge(self):
        c = self.run_engine(V201, q(ltp=2255.0, ltt="2026-10-22T11:16:25+05:30"))
        self.assertFalse(c["return_frozen"])


if __name__ == "__main__":
    unittest.main()
