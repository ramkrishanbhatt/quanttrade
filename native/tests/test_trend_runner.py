"""trend_runner_v1 / trend_runner_v1_reentry paper challengers (TREND_RUNNER_CHALLENGER_CONTRACT.md)."""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn.bars import Bar  # noqa: E402
from qtn.engine import StrategyRunner, ruleset_hash  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests.test_engine import MAIN, inject, long_snap  # noqa: E402
from tests.test_review_p1 import FAMS, D, at, open_long, q, short_snap  # noqa: E402

TR = json.loads((ROOT / "rules" / "staging" / "trend_runner_v1.json").read_text())
TRR = json.loads((ROOT / "rules" / "staging" / "trend_runner_v1_reentry.json").read_text())
SHADOW = json.loads((ROOT / "rules" / "native_v1_shadow.json").read_text())


def book(ltp, t, tbq, tsq):
    return {"ltp": ltp, "recv": t, "ltt": t, "tbq": tbq, "tsq": tsq}


def runner(rs, L=None):
    return StrategyRunner(rs, L or Ledger(":memory:"), D, 100, known_fields())


class FrozenBaseline(unittest.TestCase):
    def test_main_and_shadow_hashes_unchanged(self):
        self.assertEqual(ruleset_hash(MAIN), "f00e3ab75c00c6ab")
        self.assertEqual(ruleset_hash(SHADOW), "7f85c71d3e4bf1e7")
        self.assertNotIn("exit_policy", MAIN)

    def test_challenger_entries_identical_to_main(self):
        _, (pm,) = open_long(runner(MAIN))
        _, (pt,) = open_long(runner(TR))
        for k in ("entry_price", "initial_stop", "target1", "target2", "quantity", "entry_time"):
            self.assertEqual(pm[k], pt[k], k)
        self.assertNotEqual(pm["ruleset_hash"], pt["ruleset_hash"])
        self.assertNotIn("exit_policy", pm)


class Exits(unittest.TestCase):
    def setUp(self):
        self.r = runner(TR)
        _, (self.p,) = open_long(self.r)

    def test_no_liquidation_at_t2_but_main_does(self):
        m = runner(MAIN)
        _, (pm,) = open_long(m)
        t = at(10, 1, 10)
        m.on_quote("AAA", q(pm["target2"] + 0.01, t), [], "x", 90)
        self.r.on_quote("AAA", q(self.p["target2"] + 0.01, t), [], "x", 90)
        self.assertEqual(pm["exit_reason"], "T2 TARGET")
        self.assertFalse(self.p["return_frozen"])
        self.assertTrue(self.p["profit_protection_reached"])        # T1 still arms protection

    def test_gap_through_stop_fills_at_open_less_slippage(self):
        gap = Bar(at(10, 1), 1, self.p["initial_stop"] - 1.0, self.p["initial_stop"] - 0.5, self.p["initial_stop"] - 1.2,
                  self.p["initial_stop"] - 0.8, 100)
        self.r.on_bars("AAA", [gap], at(10, 2), "x")
        self.assertEqual(self.p["exit_reason"], "STOP")
        self.assertAlmostEqual(self.p["exit_price"], round((self.p["initial_stop"] - 1.0) * (1 - 0.0005), 4))

    def test_stop_and_target_in_same_bar_is_a_stop(self):
        wild = Bar(at(10, 1), 1, 105.0, self.p["target2"] + 1, self.p["initial_stop"] - 0.1, 105.0, 100)
        self.r.on_bars("AAA", [wild], at(10, 2), "x")
        self.assertEqual(self.p["exit_reason"], "STOP")                 # no T2 path in the challenger

    def test_late_trail_uses_m15_session_vwap_minus_1_atr_and_never_loosens(self):
        self.r.on_quote("AAA", q(107.0, at(10, 4, 50)), [], "x", 90)
        self.r.trail("AAA", at(10, 5), long_snap(m15_session_vwap=106.0, m15_atr14=0.5), "x")
        self.assertEqual(self.p["trailing_stop"], 105.5)
        n = len(self.p["trailing_history"])
        self.r.trail("AAA", at(10, 6), long_snap(m15_session_vwap=106.0, m15_atr14=0.5), "x")   # unchanged
        self.r.trail("AAA", at(10, 7), long_snap(m15_session_vwap=104.0, m15_atr14=0.5), "x")   # lower: ignored
        self.assertEqual(self.p["trailing_stop"], 105.5)
        self.assertEqual(len(self.p["trailing_history"]), n)
        snap = long_snap(m15_atr14=0.5)
        snap.put("m15_session_vwap", None, "INCOMPLETE_COVERAGE")
        self.r.trail("AAA", at(10, 8), snap, "x")                       # unknown level: stop does not move
        self.assertEqual(self.p["trailing_stop"], 105.5)

    def test_early_trail_is_main_policy_on_daily_vwap_and_5m_atr(self):
        r = runner(TR)
        B = at(9, 20)
        inject(r, "AAA", B, FAMS)
        s = long_snap(d_vwap=104.3)
        for k in list(s):
            if k.startswith("m15_"):
                s.put(k, None, "EARLY_SESSION")
        r.evaluate_bucket("AAA", "NSE_EQ|A", B, s, q(105.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
        (p,) = r.finalize_boundary(B, "x")
        r.on_quote("AAA", q(106.5, at(9, 24, 50)), [], "x", 90)
        r.trail("AAA", at(9, 25), long_snap(d_vwap=105.9, m5_atr14=0.2, m15_session_vwap=None), "x")
        self.assertAlmostEqual(p["trailing_stop"], round(105.9 - 1.8 * 0.2, 4))

    def test_short_trail_mirrors(self):
        r = runner(TR)
        B = at(11, 0)
        inject(r, "BBB", B, ("RISK-OFF / LONG EXIT STATE", "EXHAUSTION STRUCTURE (native)", "VOLUME BLAST DETECTOR"))
        r.evaluate_bucket("BBB", "NSE_EQ|B", B, short_snap(), q(95.0, B + timedelta(seconds=2)), True, B + timedelta(seconds=3))
        (p,) = r.finalize_boundary(B, "x")
        r.on_quote("BBB", q(94.5, at(11, 4, 50)), [], "x", 90)            # MFE 0.53%: no breakeven yet
        r.trail("BBB", at(11, 5), short_snap(), "x")                    # m15_session_vwap 95.9, atr 0.5 -> 96.4
        self.assertEqual(p["trailing_stop"], min(p["initial_stop"], 96.4))
        r.on_quote("BBB", q(93.0, at(11, 5, 50)), [], "x", 90)            # MFE > 1%: breakeven protection
        r.trail("BBB", at(11, 6), short_snap(), "x")
        self.assertEqual(p["trailing_stop"], 95.0)
        self.assertLessEqual(p["trailing_stop"], p["initial_stop"])
        r.on_quote("BBB", q(p["trailing_stop"] + 0.01, at(11, 7)), [], "x", 90)
        self.assertTrue(p["return_frozen"])


class FastReversal(unittest.TestCase):
    def setUp(self):
        self.r = runner(TR)
        _, (self.p,) = open_long(self.r)
        self.bar = Bar(at(10, 1), 1, 105.2, 105.4, 105.1, 105.3, 100)      # last completed 1m bar, low 105.1

    def feed(self, ltp, sec, tbq, tsq):
        self.r.on_quote("AAA", book(ltp, at(10, 2, sec), tbq, tsq), [self.bar], "x", 90)

    def test_missing_or_zero_book_is_unavailable(self):
        self.feed(105.3, 0, None, None)
        self.assertTrue(self.p["fast_reversal_status"].startswith("UNAVAILABLE"))
        self.feed(105.3, 6, 0, 0)
        self.assertTrue(self.p["fast_reversal_status"].startswith("UNAVAILABLE"))
        self.assertFalse(self.p["return_frozen"])

    def test_repeated_snapshot_copies_do_not_count(self):
        for sec in (0, 6, 12, 18):
            self.feed(105.0, sec, 1000, 4000)                           # same pair each time
        self.assertFalse(self.p["return_frozen"])
        self.assertNotIn("fast_reversal_counterfactual", self.p)

    def test_immediate_logged_price_confirmed_acts(self):
        self.feed(105.3, 0, 1000, 4000)
        self.feed(105.3, 6, 1000, 4100)
        self.feed(105.3, 12, 1000, 4200)                                # 3 distinct opposing, price above bar low
        self.assertFalse(self.p["return_frozen"])
        self.assertEqual(self.p["fast_reversal_counterfactual"]["variant"], "IMMEDIATE")
        self.feed(105.0, 18, 1000, 4300)                                # below the last 1m low: confirmed
        self.assertTrue(self.p["return_frozen"])
        self.assertTrue(self.p["exit_reason"].startswith("FAST_REVERSAL"))
        self.assertEqual(self.p["exit_price"], 105.0)
        st = [r["status"] for r in self.r.ledger.q("SELECT status FROM exit_events")]
        self.assertIn("COUNTERFACTUAL — NOT ACTED", st)

    def test_non_opposing_observation_resets(self):
        self.feed(105.0, 0, 1000, 4000)
        self.feed(105.0, 6, 1000, 4100)
        self.feed(105.0, 12, 3000, 1000)                                # bid-heavy: reset
        self.feed(105.0, 18, 1000, 4200)
        self.assertFalse(self.p["return_frozen"])


class RevisedBar(unittest.TestCase):
    def test_late_exchange_bar_is_retested_against_the_stop_in_force(self):
        r = runner(TR)
        _, (p,) = open_long(r)
        p.update(trailing_stop=104.5, stop_since=at(10, 1).isoformat())
        tick_bar = Bar(at(10, 2), 1, 105.0, 105.1, 104.6, 104.8, 100)
        r.on_bars("AAA", [tick_bar], at(10, 3), "x")
        self.assertFalse(p["return_frozen"])
        r.on_revised_bar("AAA", Bar(at(10, 2), 1, 105.0, 105.1, 104.4, 104.8, 100, "feed_i1"), "x")
        self.assertTrue(p["return_frozen"])
        self.assertEqual(p["revised_bar_retest"], at(10, 2).isoformat())

    def test_bar_before_the_current_stop_is_not_retested(self):
        r = runner(TR)
        _, (p,) = open_long(r)
        p.update(trailing_stop=104.5, stop_since=at(10, 5).isoformat(), evidence_until=at(10, 5).isoformat())
        r.on_revised_bar("AAA", Bar(at(10, 2), 1, 105.0, 105.1, 104.0, 104.8, 100, "feed_i1"), "x")
        self.assertFalse(p["return_frozen"])

    def test_main_never_retests(self):
        m = runner(MAIN)
        _, (p,) = open_long(m)
        p.update(trailing_stop=104.5, stop_since=at(10, 1).isoformat(), evidence_until=at(10, 3).isoformat())
        m.on_revised_bar("AAA", Bar(at(10, 2), 1, 105.0, 105.1, 104.0, 104.8, 100, "feed_i1"), "x")
        self.assertFalse(p["return_frozen"])


class ReEntry(unittest.TestCase):
    def diamond(self, r, B, price):
        inject(r, "AAA", B, FAMS)
        rows = r.evaluate_bucket("AAA", "NSE_EQ|A", B, long_snap(ltp=price), q(price, B + timedelta(seconds=3)), True,
                                 B + timedelta(seconds=4))
        return rows[0][6], r.finalize_boundary(B, "x")

    def exit_first(self, r):
        _, (p,) = open_long(r)
        r.on_quote("AAA", q(p["initial_stop"] - 0.01, at(10, 7, 30)), [], "x", 90)
        self.assertTrue(p["return_frozen"])
        return p

    def test_exit_only_challenger_never_reenters(self):
        r = runner(TR)
        self.exit_first(r)
        why, opened = self.diamond(r, at(10, 30), 105.0)
        self.assertEqual(opened, [])
        self.assertIn("POSITION_EXISTS", why)

    def test_reentry_needs_new_bucket_cooldown_and_limit_and_survives_restart(self):
        L = Ledger(":memory:")
        r = runner(TRR, L)
        p1 = self.exit_first(r)                                         # exit 10:07:30
        why, opened = self.diamond(r, at(10, 10), 105.0)                # bucket 10:05-10:10 began before the exit
        self.assertIn("REENTRY_NEEDS_NEW_BUCKET_AFTER_EXIT", why)
        why, opened = self.diamond(r, at(10, 15), 105.0)                # new bucket, but cooldown runs to 10:22:30
        self.assertIn("REENTRY_COOLDOWN", why)
        why, opened = self.diamond(r, at(10, 25), 105.2)
        self.assertEqual(len(opened), 1, why)
        p2 = opened[0]
        self.assertEqual((p2["id"], p2["episode"], p2["prior_position_id"]), (p1["id"] + "#2", 2, p1["id"]))
        self.assertEqual(p2["entry_price"], 105.2)                      # new trade, not the old price
        self.assertTrue(r.calls[p1["id"]]["return_frozen"])             # closed episode stays visible and frozen
        self.assertFalse(r.calls[p2["id"]].get("return_frozen"))
        r2 = runner(TRR, L)                                            # restart over the same ledger
        self.assertEqual(sorted(r2.positions), sorted([p1["id"], p2["id"]]))
        why, opened = self.diamond(r2, at(10, 45), 105.3)
        self.assertEqual(opened, [])
        self.assertIn("POSITION_EXISTS", why)                           # episode 2 still open
        r2.on_quote("AAA", q(p2["initial_stop"] - 0.01, at(10, 46)), [], "x", 90)
        why, opened = self.diamond(r2, at(11, 10), 105.3)
        self.assertIn("REENTRY_LIMIT", why)
        s = r2.summary()
        self.assertEqual(s["reentries"], 1)
        self.assertAlmostEqual(s["cumulative_entry_notional"], 100 * (p1["entry_price"] + p2["entry_price"]))
        self.assertEqual(s["deployed_notional"], 0)
        booked = sum(100 * (x["exit_price"] - x["entry_price"]) for x in r2.positions.values())
        self.assertAlmostEqual(s["overall_day_pct"], round(100 * booked / s["cumulative_entry_notional"], 4), places=3)


class PendingExitRestart(unittest.TestCase):
    def test_exit_family_without_quote_waits_and_survives_restart(self):
        L = Ledger(":memory:")
        r = runner(TR, L)
        _, (p,) = open_long(r)
        B = at(10, 15)
        inject(r, "AAA", B, ("RISK-OFF / LONG EXIT STATE",))
        r.on_exit_events("AAA", B, q(104.0, B - timedelta(seconds=30)), B + timedelta(seconds=3), "x")   # stale quote
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        r2 = runner(TR, L)
        p2 = r2.positions[p["id"]]
        r2.on_quote("AAA", q(103.9, B + timedelta(seconds=20)), [], "x", 90)
        self.assertTrue(p2["return_frozen"])
        self.assertTrue(p2["exit_reason"].startswith("EXIT FAMILY"))
        self.assertEqual(p2["exit_signal_time"], B.isoformat())


if __name__ == "__main__":
    unittest.main()
