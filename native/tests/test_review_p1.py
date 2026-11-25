"""Regressions for CODEX_REVIEW_2026-10-16 findings (P1 + P2 post-exit LTP). Written failing-first."""
import copy
import json
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.bars import Bar, InstrumentBars  # noqa: E402
from qtn.config import Config  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.engine import StrategyRunner  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from qtn.timeutil import IST  # noqa: E402

from tests.test_engine import MAIN, inject, long_snap  # noqa: E402

D = date(2026, 10, 16)


# Test isolation (20 Nov): these fixture desks simulate past sessions but load the sizing policy against the real
# clock from the checkout's live data/ folder. From the policy's effective date that turned every fixture entry into
# a sizing reservation. Keep these legacy-quantity fixtures independent of the operator's live policy file.
from unittest.mock import patch as _patch_policy  # noqa: E402
_NO_LIVE_SIZING_POLICY = _patch_policy('qtn.paper_quantity.load_policy', return_value=None)


def setUpModule():
    _NO_LIVE_SIZING_POLICY.start()


def tearDownModule():
    _NO_LIVE_SIZING_POLICY.stop()
FAMS = ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR")


def at(h, m, s=0):
    return datetime(D.year, D.month, D.day, h, m, s, tzinfo=IST)


def q(ltp, t, ltt=None):
    return {"ltp": ltp, "recv": t, "ltt": ltt if ltt is not None else t}


def open_long(r, B=None, price=105.0):
    B = B or at(10, 0)
    inject(r, "AAA", B, FAMS)
    rows = r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(), q(price, B + timedelta(seconds=3)), True, B + timedelta(seconds=4))
    opened = r.finalize_boundary(B, "x")
    return rows, opened


def short_snap():
    return long_snap(ltp=95.0, d_vwap=97.0, m15_session_vwap=95.9, m5_close=95.5, m5_open=96.5, m1_open=95.5,
                     day_range_location=0.2, d_close=95.0, d_ema20=100.0, m15_close=95.5, m15_ema20=97.0,
                     m15_low=95.8, m15_atr14=0.5)


class TestTrailChronology(unittest.TestCase):
    """P1: an extreme observed BEFORE a stop was tightened must never trigger that tightened stop."""

    def test_long_old_low_does_not_hit_new_trail(self):
        L = Ledger(":memory:")
        r = StrategyRunner(MAIN, L, D, 100, known_fields())
        _, (p,) = open_long(r)
        self.assertLess(p["initial_stop"], 104.9)
        dip = Bar(at(10, 1), 1, 105.0, 105.0, 104.9, 104.95, 100)          # after entry, above initial stop
        r.on_quote("AAA", q(104.9, at(10, 1, 30)), [dip], "x", 90)
        self.assertFalse(p["return_frozen"])
        run = Bar(at(10, 2), 1, 104.95, 106.3, 104.95, 106.3, 100)
        r.on_quote("AAA", q(106.3, at(10, 2, 50)), [dip, run], "x", 90)
        self.assertTrue(p["profit_protection_reached"])
        r.on_bars("AAA", [dip, run], at(10, 3), "x")
        r.trail("AAA", at(10, 3), long_snap(m15_session_vwap=100.0), "x")
        self.assertEqual(p["trailing_stop"], 105.0)                          # breakeven trail
        r.on_quote("AAA", q(106.4, at(10, 3, 10)), [dip, run], "x", 90)
        self.assertFalse(p["return_frozen"], "old 104.9 low re-used against the 105 trail")
        # a genuinely new low after the trail does stop it out
        r.on_quote("AAA", q(104.99, at(10, 3, 40)), [dip, run], "x", 90)
        self.assertTrue(p["return_frozen"])
        self.assertEqual(p["exit_reason"], "TRAIL STOP")

    def test_short_old_high_does_not_hit_new_trail(self):
        L = Ledger(":memory:")
        r = StrategyRunner(MAIN, L, D, 100, known_fields())
        B = at(11, 0)
        inject(r, "BBB", B, ("RISK-OFF / LONG EXIT STATE", "EXHAUSTION STRUCTURE (native)", "VOLUME BLAST DETECTOR"))
        r.evaluate_bucket("BBB", "NSE_EQ|B", B, short_snap(), q(95.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
        (p,) = r.finalize_boundary(B, "x")
        pop = Bar(at(11, 1), 1, 95.0, 95.1, 95.0, 95.05, 100)
        r.on_quote("BBB", q(95.1, at(11, 1, 30)), [pop], "x", 90)
        drop = Bar(at(11, 2), 1, 95.05, 95.05, 93.9, 93.9, 100)
        r.on_quote("BBB", q(93.9, at(11, 2, 50)), [pop, drop], "x", 90)
        r.on_bars("BBB", [pop, drop], at(11, 3), "x")
        r.trail("BBB", at(11, 3), short_snap(), "x")
        self.assertEqual(p["trailing_stop"], 95.0)
        r.on_quote("BBB", q(93.8, at(11, 3, 10)), [pop, drop], "x", 90)
        self.assertFalse(p["return_frozen"], "old 95.1 high re-used against the 95.0 trail")

    def test_mfe_mae_keep_lifetime_extremes(self):
        L = Ledger(":memory:")
        r = StrategyRunner(MAIN, L, D, 100, known_fields())
        _, (p,) = open_long(r)
        dip = Bar(at(10, 1), 1, 105.0, 105.2, 104.9, 105.0, 100)
        r.on_quote("AAA", q(105.0, at(10, 2, 10)), [dip], "x", 90)   # bar completed at 10:02, consumed once
        self.assertAlmostEqual(p["mae_pct"], 100 * (104.9 / 105 - 1), places=4)


class TestQuoteFreshness(unittest.TestCase):
    """P1: a freshly RECEIVED snapshot of an OLD trade is not a tradable post-qualification price."""

    def test_old_exchange_time_cannot_open(self):
        L = Ledger(":memory:")
        r = StrategyRunner(MAIN, L, D, 100, known_fields())
        B = at(10, 0)
        inject(r, "AAA", B, FAMS)
        rows = r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(), q(105.0, at(10, 0, 3), ltt=at(9, 0)), True, at(10, 0, 4))
        self.assertEqual(r.finalize_boundary(B, "x"), [])
        self.assertIn("NO_FRESH_POST_QUALIFICATION_TRADE", rows[0][6])

    def test_missing_ltt_cannot_open(self):
        L = Ledger(":memory:")
        r = StrategyRunner(MAIN, L, D, 100, known_fields())
        B = at(10, 0)
        inject(r, "AAA", B, FAMS)
        qq = {"ltp": 105.0, "recv": at(10, 0, 3), "ltt": None}
        r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(), qq, True, at(10, 0, 4))
        self.assertEqual(r.finalize_boundary(B, "x"), [])

    def test_exit_and_pending_exit_require_post_event_trade(self):
        L = Ledger(":memory:")
        r = StrategyRunner(MAIN, L, D, 100, known_fields())
        _, (p,) = open_long(r)
        B = at(10, 30)
        inject(r, "AAA", B, ("RISK-OFF / LONG EXIT STATE",))
        r.on_exit_events("AAA", B, q(104.0, at(10, 30, 2), ltt=at(10, 29, 40)), at(10, 30, 3), "x")
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        r.on_quote("AAA", q(103.9, at(10, 30, 5), ltt=at(10, 29, 50)), [], "x", 90)  # old trade, new receipt
        self.assertFalse(p["return_frozen"])
        r.on_quote("AAA", q(103.8, at(10, 30, 9), ltt=at(10, 30, 8)), [], "x", 90)
        self.assertTrue(p["return_frozen"])
        self.assertEqual(p["exit_price"], 103.8)

    def test_out_of_order_tick_not_forwarded_to_positions(self):
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]
        desk = Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), members, [MAIN], D, "fixture", known_fields())
        r = desk.runners[0]
        _, (p,) = open_long(r)
        desk.on_quote({"key": "NSE_EQ|A", "ltp": 106.0, "recv": at(10, 5), "ltt": at(10, 5)})
        self.assertEqual(p["ltp"], 106.0)
        desk.on_quote({"key": "NSE_EQ|A", "ltp": 90.0, "recv": at(10, 5, 2), "ltt": at(10, 4)})  # older trade
        self.assertEqual(p["ltp"], 106.0)
        self.assertFalse(p["return_frozen"])


class TestCandleCoverage(unittest.TestCase):
    """P1: elapsed interval != observed coverage."""

    def test_single_minute_is_not_a_complete_5m_bar(self):
        ib = InstrumentBars("K")
        ib.on_tick(at(9, 19, 10), 100.0, 1000)
        ib.on_tick(at(9, 19, 40), 100.5, 1200)
        done, _ = ib.aggregate(5, at(9, 20))
        self.assertEqual(len(done), 1)
        self.assertFalse(done[0].complete)
        self.assertEqual(done[0].missing_unknown, 4)

    def test_rest_batch_resolves_no_trade_minutes(self):
        ib = InstrumentBars("K")
        rows = [[(at(9, 15) + timedelta(minutes=m)).isoformat(), 100, 101, 99, 100, 10, 0] for m in (0, 1, 3, 4)]
        ib.ingest_candles(list(reversed(rows)), covered_until=at(9, 20))
        done, _ = ib.aggregate(5, at(9, 20))
        self.assertTrue(done[0].complete)          # 09:17 missing inside an exchange-candle batch = no trades
        self.assertEqual(done[0].missing_unknown, 0)

    def test_fresh_flags_require_complete_coverage(self):
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]
        desk = Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), members, [MAIN], D, "fixture", known_fields())
        ib = desk.bars["NSE_EQ|A"]
        ib.on_tick(at(9, 19, 10), 100.0, 1000)
        ib.on_tick(at(9, 19, 50), 100.2, 1100)
        f = desk.fresh_flags(ib, at(9, 20))
        self.assertTrue(f["m1"])
        self.assertFalse(f["m5"])

    def test_incomplete_last_bar_makes_features_unknown(self):
        from qtn.features import build_snapshot
        ib = InstrumentBars("K")
        rows = [[(at(9, 15) + timedelta(minutes=m)).isoformat(), 100, 101, 99, 100, 10, 0] for m in range(0, 25)]
        ib.ingest_candles(list(reversed(rows)), covered_until=at(9, 40))
        ib.on_tick(at(9, 44, 30), 101.0, 5000)  # 09:40-09:43 never observed
        s = build_snapshot(ib, at(9, 45), [], {"ltp": 101.0})
        self.assertIsNone(s["m5_close"])
        self.assertEqual(s.status["m5_close"], "INCOMPLETE_COVERAGE")


class TestAsOfSnapshot(unittest.TestCase):
    """P1: an evaluation for boundary B never reads a quote whose trade happened after B."""

    def test_catch_up_uses_asof_quote_or_bars(self):
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]
        desk = Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), members, [MAIN], D, "fixture", known_fields())
        ib = desk.bars["NSE_EQ|A"]
        rows = [[(at(9, 15) + timedelta(minutes=m)).isoformat(), 100, 101, 99, 100, 10, 0] for m in range(0, 45)]
        ib.ingest_candles(list(reversed(rows)), covered_until=at(10, 0))
        desk.on_quote({"key": "NSE_EQ|A", "ltp": 100.4, "recv": at(10, 0, 31), "ltt": at(10, 0, 30), "atp": 99.0,
                       "vtt": 1000, "cp": 98.0, "day_open": 99, "day_high": 101, "day_low": 98})
        desk.on_quote({"key": "NSE_EQ|A", "ltp": 120.0, "recv": at(10, 2, 31), "ltt": at(10, 2, 30), "atp": 110.0,
                       "vtt": 9000, "cp": 98.0, "day_open": 99, "day_high": 120, "day_low": 98})
        desk.evaluate_boundary(at(10, 1), live=False, now=at(10, 2, 40))
        B, snap = desk.snapshots["AAA"]
        self.assertEqual(B, at(10, 1))
        self.assertEqual(snap["ltp"], 100.4)
        self.assertEqual(snap["d_vwap"], 99.0)
        self.assertNotEqual(snap["d_high"], 120)

    def test_no_asof_quote_marks_quote_fields_unavailable(self):
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]
        desk = Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), members, [MAIN], D, "fixture", known_fields())
        ib = desk.bars["NSE_EQ|A"]
        rows = [[(at(9, 15) + timedelta(minutes=m)).isoformat(), 100, 101, 99, 100, 10, 0] for m in range(0, 45)]
        ib.ingest_candles(list(reversed(rows)), covered_until=at(10, 0))
        desk.on_quote({"key": "NSE_EQ|A", "ltp": 120.0, "recv": at(10, 2, 31), "ltt": at(10, 2, 30), "atp": 110.0, "vtt": 9000})
        desk.evaluate_boundary(at(9, 50), live=False, now=at(10, 2, 40))
        _, snap = desk.snapshots["AAA"]
        self.assertEqual(snap["ltp"], 100)               # last completed 1m close at/before 09:50
        self.assertIsNone(snap["d_vwap"])                # exchange ATP not known as of 09:50
        self.assertEqual(snap.status["d_vwap"], "UNAVAILABLE_ASOF")


class TestRuleHashIsolation(unittest.TestCase):
    """P1: positions/calls/events belong to an immutable configuration hash."""

    def _changed(self, **risk):
        rs = copy.deepcopy(MAIN)
        rs["risk"].update(risk)
        return rs

    def test_same_version_json_change_does_not_adopt_old_positions(self):
        L = Ledger(":memory:")
        r1 = StrategyRunner(MAIN, L, D, 100, known_fields())
        _, (p,) = open_long(r1)
        r2 = StrategyRunner(self._changed(time_exit_ist="11:00"), L, D, 100, known_fields())
        self.assertNotEqual(r1.hash, r2.hash)
        self.assertEqual(r2.positions, {})
        self.assertEqual(r2.calls, {})
        self.assertEqual(r2.events, {})

    def test_desk_monitors_orphaned_positions_under_original_policy(self):
        L = Ledger(":memory:")
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]
        d1 = Desk(Config({"HOME": "/tmp"}), L, members, [MAIN], D, "fixture", known_fields())
        _, (p,) = open_long(d1.runners[0])
        changed = self._changed(time_exit_ist="11:00")
        changed["version"] = "native-v1.0.1-test"
        d2 = Desk(Config({"HOME": "/tmp"}), L, members, [changed], D, "fixture", known_fields())
        mon = [r for r in d2.runners if r.monitor_only]
        self.assertEqual(len(mon), 1)
        self.assertEqual(mon[0].hash, d1.runners[0].hash)
        self.assertIn(p["id"], mon[0].positions)
        self.assertEqual(mon[0].rs["risk"]["time_exit_ist"], "15:20")    # original lifecycle policy kept
        mon[0].time_exit(at(11, 5), {"NSE_EQ|A": q(106.0, at(11, 5, 1))}, at(11, 5, 2), "x")
        self.assertFalse(mon[0].positions[p["id"]]["return_frozen"])
        # the monitor-only runner never opens new positions
        inject(mon[0], "AAA", at(11, 10), FAMS)
        mon[0].evaluate_bucket("AAA", "NSE_EQ|A", at(11, 10), long_snap(), q(105, at(11, 10, 3)), True, at(11, 10, 4))
        self.assertEqual(mon[0].finalize_boundary(at(11, 10), "x"), [])
        sums = [r.summary() for r in d2.runners]
        self.assertEqual(len({s["config_hash"] for s in sums}), 2)

    def test_ruleset_snapshot_is_persisted(self):
        L = Ledger(":memory:")
        r = StrategyRunner(MAIN, L, D, 100, known_fields())
        self.assertEqual(L.ruleset(r.hash)["version"], MAIN["version"])


class TestPostExitTracking(unittest.TestCase):
    """P2: booked values freeze; current LTP keeps updating (position AND call) and is persisted."""

    def test_call_ltp_updates_after_exit(self):
        L = Ledger(":memory:")
        r = StrategyRunner(MAIN, L, D, 100, known_fields())
        _, (p,) = open_long(r)
        B = at(10, 15)
        inject(r, "AAA", B, ("RISK-OFF / LONG EXIT STATE",))
        r.on_exit_events("AAA", B, q(104.0, at(10, 15, 2)), at(10, 15, 3), "x")
        booked = p["booked_pct"]
        r.on_quote("AAA", q(112.0, at(10, 40)), [], "x", 90)
        call = r.calls[p["id"]]
        self.assertEqual(call["ltp"], 112.0)
        self.assertEqual(call["gain_since_entry_pct"], booked)
        self.assertGreater(call["after_exit_pct"], 0)
        self.assertEqual(call["ltp_time"], at(10, 40).isoformat(timespec="seconds"))
        stored = [x for x in L.positions(str(D)) if x["id"] == p["id"]][0]
        self.assertEqual(stored["ltp"], 112.0)
        self.assertEqual(stored["booked_pct"], booked)


class TestSessionRollover(unittest.TestCase):
    def test_no_evaluation_outside_bound_session(self):
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]
        desk = Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), members, [MAIN], D, "fixture", known_fields())
        desk.last_boundary = at(15, 30)
        nxt = datetime(2026, 10, 19, 9, 30, tzinfo=IST)
        self.assertEqual(desk.boundaries_due(nxt), [])


if __name__ == "__main__":
    unittest.main()


class TestReportCurrentVsFrozen(unittest.TestCase):
    def test_exited_call_shows_current_ltp_and_frozen_booked(self):
        from qtn.report import _call_view
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A"}]
        desk = Desk(Config({"HOME": "/tmp"}), Ledger(":memory:"), members, [MAIN], D, "fixture", known_fields())
        r = desk.runners[0]
        _, (p,) = open_long(r)
        inject(r, "AAA", at(10, 15), ("RISK-OFF / LONG EXIT STATE",))
        r.on_exit_events("AAA", at(10, 15), q(104.0, at(10, 15, 2)), at(10, 15, 3), "x")
        desk.on_quote({"key": "NSE_EQ|A", "ltp": 112.0, "recv": at(10, 40), "ltt": at(10, 40), "cp": 100.0})
        v = _call_view(r.calls[p["id"]], desk)
        self.assertEqual(v["ltp"], 112.0)
        self.assertAlmostEqual(v["percent_change"], 12.0)
        self.assertAlmostEqual(v["gain_since_entry_pct"], 100 * (104 / 105 - 1), places=4)
        self.assertTrue(v["return_frozen"])
        self.assertGreater(v["after_exit_pct"], 7)
