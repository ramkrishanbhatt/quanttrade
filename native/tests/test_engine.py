import json
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.engine import StrategyRunner, iso  # noqa: E402
from qtn.features import Snapshot  # noqa: E402
from qtn.ledger import Ledger, strategy_summary  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

D = date(2026, 10, 16)
MAIN = json.loads((ROOT / "rules" / "native_v1_main.json").read_text())


def at(h, m, s=0):
    return datetime(D.year, D.month, D.day, h, m, s, tzinfo=IST)


def long_snap(**over):
    s = Snapshot()
    base = dict(ltp=105.0, d_vwap=103.0, m15_session_vwap=104.0, m5_close=104.0, m5_open=103.0, m1_open=104.5,
                day_range_location=0.8, d_close=105.0, d_ema20=99.0, m15_close=104.0, m15_ema20=102.0,
                m15_high=104.0, m15_low=103.0, m15_atr14=0.5, m5_high=104.2, m5_low=103.0, m5_atr14=0.4)
    base.update(over)
    for k, v in base.items():
        s.put(k, v)
    for k in ("w_close_1", "w_sma10_1", "w_supertrend_1", "w_close_2", "w_sma10_2", "w_supertrend_2"):
        s.put(k, None, "INSUFFICIENT")
    return s


def inject(r, sym, B, fams, live=True):
    b = iso(B)
    for f in fams:
        r.events.setdefault(sym, {}).setdefault(b, {})[f] = live
        r.ev_time[(sym, b, f)] = b
        r.first_event.setdefault((sym, f), b)


def quote(ltp, t):
    return {"ltp": ltp, "recv": t, "ltt": t}


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.L = Ledger(":memory:")
        self.r = StrategyRunner(MAIN, self.L, D, 100, known_fields())

    def entry(self, B=None, fams=("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR"), live=True):
        B = B or at(10, 0)
        inject(self.r, "AAA", B, fams, live)
        rows = self.r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(), quote(105.0, B + timedelta(seconds=3)), live, B + timedelta(seconds=4))
        opened = self.r.finalize_boundary(B, "x")
        return rows, opened

    def test_correlated_families_one_credit(self):
        rows, opened = self.entry(fams=("BREAKOUT DETECTOR", "VOLUME BLAST DETECTOR"))
        self.assertEqual(opened, [])
        self.assertEqual(rows[0][5], "DISCOVERY")
        self.assertIn("CONFLUENCE_BELOW_2_CREDIT_GROUPS", rows[0][6])

    def test_diamond_opens_once_with_fallback_qty(self):
        rows, opened = self.entry()
        self.assertEqual(len(opened), 1)
        p = opened[0]
        self.assertEqual((p["quantity"], p["quantity_source"], p["entry_price"]), (100, "fallback_100", 105.0))
        self.assertLess(p["initial_stop"], 105.0)
        self.assertAlmostEqual(p["target1"] - 105.0, 1.6 * (105.0 - p["initial_stop"]))
        # restart: a fresh runner over the same ledger must not duplicate
        r2 = StrategyRunner(MAIN, self.L, D, 100, known_fields())
        inject(r2, "AAA", at(10, 5), ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR"))
        rows = r2.evaluate_bucket("AAA", "NSE_EQ|A", at(10, 5), long_snap(), quote(105.1, at(10, 5, 3)), True, at(10, 5, 4))
        self.assertEqual(r2.finalize_boundary(at(10, 5), "x"), [])
        self.assertIn("POSITION_EXISTS", rows[0][6])

    def test_backfill_never_enters(self):
        rows, opened = self.entry(live=False)
        self.assertEqual(opened, [])
        self.assertIn("BACKFILL_BUCKET_NO_ENTRY", rows[0][6])

    def test_stale_or_pre_qualification_quote_blocks(self):
        B = at(10, 0)
        inject(self.r, "AAA", B, ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR"))
        rows = self.r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(), quote(105.0, B - timedelta(seconds=20)), True, B + timedelta(seconds=4))
        self.assertIn("NO_FRESH_POST_QUALIFICATION_TRADE", rows[0][6])

    def test_early_session_uses_no_15m(self):
        B = at(9, 20)
        inject(self.r, "AAA", B, ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR"))
        s = long_snap(d_vwap=104.3)
        for k in list(s):
            if k.startswith("m15_"):
                s.put(k, None, "EARLY_SESSION")
        rows = self.r.evaluate_bucket("AAA", "NSE_EQ|A", B, s, quote(105.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
        opened = self.r.finalize_boundary(B, "x")
        self.assertEqual(len(opened), 1, rows)
        self.assertEqual(opened[0]["plan"]["vwap_field"], "d_vwap")
        self.assertTrue(opened[0]["entry_assessment"]["early_15m_excluded"])

    def test_exit_family_immediate_then_post_exit(self):
        _, (p,) = self.entry()
        B = at(10, 15)
        inject(self.r, "AAA", B, ("RISK-OFF / LONG EXIT STATE",))
        self.r.on_exit_events("AAA", B, quote(104.0, B + timedelta(seconds=2)), B + timedelta(seconds=3), "x")
        self.assertTrue(p["return_frozen"])
        self.assertTrue(p["exit_reason"].startswith("EXIT FAMILY"))
        self.assertAlmostEqual(p["booked_pct"], 100 * (104.0 / 105.0 - 1), places=4)
        self.r.on_quote("AAA", quote(110.0, at(10, 20)), [], "x", 90)
        self.assertAlmostEqual(p["booked_pct"], 100 * (104.0 / 105.0 - 1), places=4)  # frozen
        self.assertGreater(p["post_exit_pct"], 0)

    def test_pre_entry_exit_alert_cannot_close(self):
        _, (p,) = self.entry()
        inject(self.r, "AAA", at(10, 0), ("RISK-OFF / LONG EXIT STATE",))
        self.r.on_exit_events("AAA", at(10, 0), quote(104.0, at(10, 0, 5)), at(10, 0, 6), "x")
        self.assertFalse(p["return_frozen"])

    def test_exit_pending_quote(self):
        _, (p,) = self.entry()
        B = at(10, 30)
        inject(self.r, "AAA", B, ("RISK-OFF / LONG EXIT STATE",))
        self.r.on_exit_events("AAA", B, quote(104.0, at(10, 20)), B + timedelta(seconds=3), "x")
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        self.r.on_quote("AAA", quote(103.5, at(10, 30, 9)), [], "x", 90)
        self.assertTrue(p["return_frozen"])
        self.assertEqual(p["exit_price"], 103.5)

    def test_short_stop_and_t2_same_update_is_ambiguous(self):
        B = at(11, 0)
        fam = ("RISK-OFF / LONG EXIT STATE", "EXHAUSTION STRUCTURE (native)", "VOLUME BLAST DETECTOR")
        inject(self.r, "BBB", B, fam)
        s = long_snap(ltp=95.0, d_vwap=97.0, m15_session_vwap=95.9, m5_close=95.5, m5_open=96.5, m1_open=95.5,
                      day_range_location=0.2, d_close=95.0, d_ema20=100.0, m15_close=95.5, m15_ema20=97.0,
                      m15_low=95.8, m15_atr14=0.5)
        rows = self.r.evaluate_bucket("BBB", "NSE_EQ|B", B, s, quote(95.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
        opened = self.r.finalize_boundary(B, "x")
        self.assertEqual(len(opened), 1, rows)
        p = opened[0]
        self.assertEqual(p["side"], "short")
        self.assertGreater(p["initial_stop"], 95.0)
        self.assertLess(p["target2"], 95.0)
        from qtn.bars import Bar
        wide = Bar(at(11, 1), 1, 95.0, p["initial_stop"] + 0.1, p["target2"] - 0.1, 95.0, 100)
        self.r.on_quote("BBB", quote(95.2, at(11, 2, 1)), [wide], "x", 90)
        self.assertTrue(p["return_frozen"])
        self.assertTrue(p["ambiguous"])
        self.assertLess(p["booked_pct"], 0)  # stop assumed first: a short stopped above entry loses

    def test_accounting_reconciles(self):
        ps = [{"strategy": "s", "session_date": "d", "side": "long", "quantity": 100, "entry_price": 100.0, "return_frozen": True,
               "exit_price": 102.0, "entry_time": "a"},
              {"strategy": "s", "session_date": "d", "side": "short", "quantity": 100, "entry_price": 200.0, "return_frozen": False,
               "ltp": 202.0, "entry_time": "b", "valuation_time": "t"},
              {"strategy": "s", "session_date": "d", "side": "long", "quantity": 100, "entry_price": 50.0, "return_frozen": False,
               "ltp": 51.0, "quote_stale": True, "entry_time": "c"}]
        s = strategy_summary(ps, "s", "v", "d", False)
        self.assertEqual(s["total_entry_value"], 35000.0)
        self.assertAlmostEqual(s["booked_contribution_pct"] + s["open_contribution_pct"], s["overall_day_pct"], places=3)
        self.assertAlmostEqual(s["booked_pnl"], 200.0)
        self.assertAlmostEqual(s["open_pnl"], -200.0)  # short loses when price rises; stale excluded
        self.assertEqual(s["status"], "INCOMPLETE")
        self.assertEqual(s["deployed_value"], 25000.0)


class TestFixtureDay(unittest.TestCase):
    def test_full_day_isolated(self):
        from qtn.config import Config
        from qtn.desk import Desk
        from qtn import fixture
        L = Ledger(":memory:")
        rs = [MAIN, json.loads((ROOT / "rules" / "native_v1_shadow.json").read_text())]
        desk = Desk(Config({"HOME": "/tmp"}), L, fixture.fixture_members(), rs, D, "fixture", known_fields())
        fixture.run_fixture_day(desk, D, until=at(11, 0), tick_s=15)
        self.assertEqual(desk.status()["feed_state"], "FIXTURE")
        ev = L.events(desk.runners[0].sid, str(D))
        self.assertTrue(ev)
        self.assertTrue(all(e["bucket_end"] >= e["event_time"] for e in ev))  # never used before bucket completion
        for r in desk.runners:
            s = r.summary()
            if s["total_entry_value"]:
                self.assertAlmostEqual((s["booked_contribution_pct"] or 0) + (s["open_contribution_pct"] or 0),
                                       s["overall_day_pct"], places=3)
            ids = [p["id"] for p in r.positions.values()]
            self.assertEqual(len(ids), len(set(ids)))
            for p in r.positions.values():
                self.assertGreaterEqual(p["entry_time"], p["qualification_time"])


if __name__ == "__main__":
    unittest.main()
