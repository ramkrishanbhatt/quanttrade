"""TR60 paper challengers (docs/research/2026-10-22/TR60_CONTRACT.md): tr60_exit_v2 (B) and tr60_exit_reentry_v2 (C).

Synthetic, labelled fixtures only: OHLCV history cannot reconstruct the order book, so no historical TR60 result exists.
"""
import copy
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qtn import rules as R  # noqa: E402
from qtn.desk import Desk  # noqa: E402
from qtn.engine import StrategyRunner, ruleset_hash  # noqa: E402
from qtn.ledger import Ledger  # noqa: E402
from qtn.registry import known_fields  # noqa: E402
from tests.test_engine import MAIN, inject, long_snap  # noqa: E402
from tests.test_review_p1 import FAMS, D, at, open_long, q, short_snap  # noqa: E402

ST = ROOT / "rules" / "staging"
A1 = json.loads((ST / "native_v1_0_1.json").read_text())
B_OLD = json.loads((ST / "superseded" / "tr60_exit_v2.json").read_text())           # 2.0.0: superseded (pre-signal pricing defect)
B = json.loads((ST / "tr60_exit_v2_1.json").read_text())             # 2.1.0: CAUSAL_POST_DECISION
C = json.loads((ST / "tr60_exit_reentry_v2_1.json").read_text())
B2 = B
SHADOW = json.loads((ROOT / "rules" / "native_v1_shadow.json").read_text())


def runner(rs, L=None):
    return StrategyRunner(rs, L or Ledger(":memory:"), D, 100, known_fields())


def bk(ltp, recv, tbq, tsq, ltt=None):
    return {"ltp": ltp, "recv": recv, "ltt": ltt if ltt is not None else recv, "tbq": tbq, "tsq": tsq}


def open_short(r, B_=None):
    B_ = B_ or at(11, 0)
    inject(r, "BBB", B_, ("RISK-OFF / LONG EXIT STATE", "EXHAUSTION STRUCTURE (native)", "VOLUME BLAST DETECTOR"))
    r.evaluate_bucket("BBB", "NSE_EQ|B", B_, short_snap(), q(95.0, B_ + timedelta(seconds=2)), True, B_ + timedelta(seconds=3))
    return r.finalize_boundary(B_, "x")


class Identity(unittest.TestCase):
    def test_hashes_and_single_factor_differences(self):
        self.assertEqual(ruleset_hash(MAIN), "f00e3ab75c00c6ab")
        self.assertEqual(ruleset_hash(SHADOW), "7f85c71d3e4bf1e7")
        self.assertEqual(ruleset_hash(A1), "238b1cb1d6a7e449")
        self.assertEqual(ruleset_hash(B_OLD), "6f0257fcec25720c")
        self.assertEqual(ruleset_hash(B), "d0b3c3fd980d9973")
        self.assertEqual(ruleset_hash(C), "7e6af84e3a8f9872")
        ident = {"ruleset_id", "version", "description", "parent", "changes_from_parent"}   # role SHADOW in all three
        self.assertEqual({k for k in set(A1) | set(B) if A1.get(k) != B.get(k)}, ident | {"exit_policy"})
        self.assertEqual({k for k in set(B) | set(C) if B.get(k) != C.get(k)}, ident | {"reentry"})
        offline = {"d756430bbf931f54", "5921943696bfea93", "42ee8d166c85bdd5"}
        active = {ruleset_hash(json.loads(f.read_text())) for f in (ROOT / "rules" / "challengers").glob("*.json")}
        self.assertFalse(active & offline)          # the owner's activation folder never holds offline-only ablations

    def test_quantity_is_the_frozen_fallback_and_identical_across_variants(self):
        got = []
        for rs in (A1, B, C):
            _, (p,) = open_long(runner(rs))
            self.assertEqual((p["quantity"], p["quantity_source"]), (100, "fallback_100"))
            got.append((p["entry_price"], p["initial_stop"], p["target1"], p["target2"], p["quantity"]))
        self.assertEqual(len(set(got)), 1)

    def test_validation(self):
        bad = copy.deepcopy(B)
        bad["exit_policy"]["technical_invalidation"]["ongoing_groups"] = ["PARTICIPATION", "TREND"]
        with self.assertRaises(R.RuleSchemaError):
            R.validate_ruleset(bad, known_fields())
        bad = copy.deepcopy(B)
        bad["exit_policy"]["fast_reversal"]["max_book_age_s"] = 0
        with self.assertRaises(R.RuleSchemaError):
            R.validate_ruleset(bad, known_fields())


class Legacy20(unittest.TestCase):
    def test_superseded_2_0_still_prices_with_the_same_message_trade(self):
        """Documents the 2.0.0 defect GPT reproduced; 2.0.0 is superseded and must not be activated."""
        r = runner(B_OLD)
        _, (p,) = open_long(r)
        r.on_quote("AAA", bk(105.0, at(10, 2), 100, 900, ltt=at(10, 1, 57)), [], "x", 90)
        self.assertTrue(p["return_frozen"])                                          # pre-decision trade used


class TrailAndTargets(unittest.TestCase):
    def test_no_t2_liquidation_and_monotonic_stored_precision_trail(self):
        r = runner(B)
        _, (p,) = open_long(r)
        r.on_quote("AAA", bk(p["target2"] + 0.01, at(10, 1, 10), 500, 500), [], "x", 90)
        self.assertFalse(p["return_frozen"])                       # T2 is a milestone only
        self.assertTrue(p["profit_protection_reached"])
        r.trail("AAA", at(10, 5), long_snap(m15_session_vwap=106.123456, m15_atr14=0.5), "x")
        self.assertEqual(p["trailing_stop"], 105.6235)
        since = p["stop_since"]
        r.trail("AAA", at(10, 6), long_snap(m15_session_vwap=106.123456, m15_atr14=0.5), "x")   # unchanged
        r.trail("AAA", at(10, 7), long_snap(m15_session_vwap=105.0, m15_atr14=0.5), "x")        # lower: ignored
        self.assertEqual((p["trailing_stop"], p["stop_since"]), (105.6235, since))
        r.on_quote("AAA", bk(105.6, at(10, 7, 20), 500, 500), [], "x", 90)                     # next trade through it
        self.assertEqual(p["exit_reason"], "TRAIL STOP")


class BookRule(unittest.TestCase):
    def setUp(self):
        self.r = runner(B)
        _, (self.p,) = open_long(self.r)

    def test_long_strictly_above_60_exits_exactly_60_and_below_do_not(self):
        t = at(10, 2)
        self.r.on_quote("AAA", bk(105.1, t, 400, 600), [], "x", 90)                   # exactly 60% ask
        self.assertFalse(self.p["return_frozen"])
        self.r.on_quote("AAA", bk(105.1, t + timedelta(seconds=2), 410, 590), [], "x", 90)   # 59%
        self.assertFalse(self.p["return_frozen"])
        self.r.on_quote("AAA", bk(105.05, t + timedelta(seconds=4), 399, 601), [], "x", 90)  # 60.1%
        self.assertEqual(self.p["paper_state"], "EXIT PENDING QUOTE")                 # signal; same-message trade = mark
        self.r.on_quote("AAA", bk(105.0, t + timedelta(seconds=6), 500, 500, ltt=t + timedelta(seconds=5)), [], "x", 90)
        self.assertTrue(self.p["return_frozen"])
        self.assertTrue(self.p["exit_reason"].startswith("BOOK REVERSAL"))
        self.assertEqual(self.p["exit_price"], 105.0)                                  # first trade after the decision
        self.assertEqual(self.p["book_observations"]["n"], 3)

    def test_short_mirror(self):
        r = runner(B)
        (p,) = open_short(r)
        t = at(11, 2)
        r.on_quote("BBB", bk(94.9, t, 600, 400), [], "x", 90)                         # exactly 60% bid
        self.assertFalse(p["return_frozen"])
        r.on_quote("BBB", bk(94.95, t + timedelta(seconds=3), 610, 390), [], "x", 90)  # 61% bid
        r.on_quote("BBB", bk(95.0, t + timedelta(seconds=5), 500, 500, ltt=t + timedelta(seconds=4)), [], "x", 90)
        self.assertTrue(p["return_frozen"])
        self.assertIn("standing bid share 61.0%", p["exit_reason"])

    def test_exit_before_stop_can_book_a_loss(self):
        self.r.on_quote("AAA", bk(104.6, at(10, 2), 100, 900), [], "x", 90)
        self.r.on_quote("AAA", bk(104.6, at(10, 2, 2), 500, 500, ltt=at(10, 2, 1)), [], "x", 90)
        self.assertGreater(104.6, self.p["trailing_stop"])                             # no stop involved
        self.assertTrue(self.p["return_frozen"])
        self.assertLess(self.p["booked_pct"], 0)

    def test_invalid_quantities_are_unknown_not_reversal(self):
        for i, (tb, ts) in enumerate([(None, 900), (-1, 900), (float("nan"), 900), (0, 0), ("x", 1)]):
            self.r.on_quote("AAA", bk(105.0, at(10, 2, i * 2), tb, ts), [], "x", 90)
        self.assertFalse(self.p["return_frozen"])
        self.assertEqual(self.p["book_observations"]["unknown"], 5)

    def test_stale_out_of_order_and_pre_entry_books_are_ignored(self):
        now = at(10, 3)
        self.r.on_book("AAA", bk(105.0, now - timedelta(seconds=6), 100, 900), now, "x")         # 6 s old > 5 s
        self.assertFalse(self.p["return_frozen"])
        self.assertEqual(self.p["book_observations"]["stale"], 1)
        self.r.on_book("AAA", bk(105.0, at(9, 59), 100, 900), at(9, 59, 1), "x")               # before entry
        self.assertFalse(self.p["return_frozen"])
        self.r.on_book("AAA", bk(105.0, at(10, 4), 500, 500), at(10, 4), "x")
        self.r.on_book("AAA", bk(105.0, at(10, 3, 59), 100, 900), at(10, 4), "x")              # out of order
        self.assertFalse(self.p["return_frozen"])
        self.assertEqual(self.p["book_observations"]["out_of_order"], 1)

    def test_book_only_update_waits_for_a_new_trade_and_never_uses_the_old_ltp(self):
        self.r.on_quote("AAA", bk(105.2, at(10, 2), 500, 500), [], "x", 90)
        self.r.on_book("AAA", bk(105.2, at(10, 2, 30), 100, 900, ltt=at(10, 2)), at(10, 2, 30), "x")
        self.assertEqual(self.p["paper_state"], "EXIT PENDING QUOTE")
        self.assertFalse(self.p["return_frozen"])
        self.r.on_quote("AAA", bk(104.9, at(10, 2, 40), 100, 900), [], "x", 90)                # first new trade
        self.assertTrue(self.p["return_frozen"])
        self.assertEqual(self.p["exit_price"], 104.9)
        self.assertEqual(self.p["exit_signal_time"], at(10, 2, 30).isoformat())

    def test_repeated_identical_book_snapshot_is_not_a_new_observation(self):
        self.r.on_book("AAA", bk(105.0, at(10, 2), 500, 500, ltt=at(10, 1)), at(10, 2), "x")
        self.r.on_book("AAA", bk(105.0, at(10, 2, 1), 500, 500, ltt=at(10, 1)), at(10, 2, 1), "x")
        self.assertEqual((self.p["book_observations"]["n"], self.p["book_observations"]["duplicate"]), (1, 1))

    def test_stop_and_book_on_the_same_trade_exit_once_by_the_stop(self):
        L = self.r.ledger
        self.r.on_quote("AAA", bk(self.p["initial_stop"] - 0.01, at(10, 2), 100, 900), [], "x", 90)
        self.assertTrue(self.p["exit_reason"].startswith("STOP"))
        rows = L.db.execute("SELECT family FROM exit_events WHERE position_id=?", (self.p["id"],)).fetchall()
        self.assertEqual(rows, [])                                                     # the book rule never fired
        frozen = dict(self.p)
        self.r.on_quote("AAA", bk(self.p["initial_stop"] - 1, at(10, 3), 100, 900), [], "x", 90)
        for k in ("exit_price", "exit_time", "exit_reason", "booked_pct", "booked_pnl"):
            self.assertEqual(self.p[k], frozen[k])                                     # frozen booking
        self.assertNotEqual(self.p["post_exit_pct"], 0.0)                              # post-exit tracked apart

    def test_pending_exit_survives_restart(self):
        L = Ledger(":memory:")
        r = runner(B, L)
        _, (p,) = open_long(r)
        r.on_book("AAA", bk(105.0, at(10, 2), 100, 900, ltt=at(10, 1)), at(10, 2), "x")
        self.assertEqual(p["paper_state"], "EXIT PENDING QUOTE")
        r2 = runner(B, L)
        p2 = r2.positions[p["id"]]
        self.assertEqual(p2["paper_state"], "EXIT PENDING QUOTE")
        r2.on_quote("AAA", bk(104.8, at(10, 2, 9), 500, 500), [], "x", 90)
        self.assertTrue(p2["return_frozen"])
        self.assertEqual(p2["exit_price"], 104.8)

    def test_main_ignores_the_book(self):
        m = runner(MAIN)
        _, (pm,) = open_long(m)
        m.on_quote("AAA", bk(105.0, at(10, 2), 1, 999), [], "x", 90)
        self.assertFalse(pm["return_frozen"])
        self.assertIsNone(m.book_rule)


class TechnicalInvalidation(unittest.TestCase):
    def setUp(self):
        self.r = runner(B)
        _, (self.p,) = open_long(self.r)
        self.qt = bk(104.0, at(10, 5, 2), 500, 500)

    def test_structure_fail_exits_without_waiting_for_stop(self):
        self.r.health_check("AAA", at(10, 5), long_snap(ltp=102.5), self.qt, at(10, 5, 3), "x")   # below d_vwap 103
        self.r.on_quote("AAA", bk(102.5, at(10, 5, 5), 500, 500, ltt=at(10, 5, 4)), [], "x", 90)
        self.assertTrue(self.p["return_frozen"])
        self.assertIn("STRUCTURE FAIL", self.p["exit_reason"])
        self.assertEqual(self.p["exit_signal_time"], at(10, 5).isoformat())

    def test_two_ongoing_groups_fail_exits(self):
        snap = long_snap(m5_close=103.5, m5_open=104.0, day_range_location=0.3)     # MOMENTUM and RANGE fail
        self.r.health_check("AAA", at(10, 5), snap, self.qt, at(10, 5, 3), "x")
        self.r.on_quote("AAA", bk(103.9, at(10, 5, 5), 500, 500, ltt=at(10, 5, 4)), [], "x", 90)
        self.assertTrue(self.p["return_frozen"])
        self.assertIn("1 of 3 ongoing groups PASS", self.p["exit_reason"])

    def test_unknown_is_a_data_alarm_not_a_fail(self):
        snap = long_snap(m5_close=None, day_range_location=None)                    # MOMENTUM/RANGE unknown
        self.r.health_check("AAA", at(10, 5), snap, self.qt, at(10, 5, 3), "x")
        self.assertFalse(self.p["return_frozen"])
        self.assertEqual(self.p["health"]["status"], "UNKNOWN")

    def test_expired_discovery_or_missing_volume_blast_is_not_invalidation(self):
        self.r.events.clear()                                                        # no current confluence at all
        self.r.health_check("AAA", at(10, 30), long_snap(), self.qt, at(10, 30, 3), "x")
        self.assertFalse(self.p["return_frozen"])
        self.assertEqual(self.p["health"]["status"], "HEALTHY")
        self.assertNotIn("PARTICIPATION", self.p["health"]["groups"])

    def test_unchanged_inputs_are_not_reevaluated_and_no_quote_means_pending(self):
        self.r.health_check("AAA", at(10, 5), long_snap(), self.qt, at(10, 5, 3), "x")
        first = self.p["health"]["evaluated_at"]
        self.r.health_check("AAA", at(10, 10), long_snap(), self.qt, at(10, 10, 3), "x")
        self.assertEqual(self.p["health"]["evaluated_at"], first)
        stale = bk(104.0, at(10, 9), 500, 500)                                       # last trade before the signal
        self.r.health_check("AAA", at(10, 15), long_snap(ltp=102.0), stale, at(10, 15, 3), "x")
        self.assertEqual(self.p["paper_state"], "EXIT PENDING QUOTE")


class ReEntryC(unittest.TestCase):
    def diamond(self, r, B_, price, sym="AAA"):
        inject(r, sym, B_, FAMS)
        rows = r.evaluate_bucket(sym, "NSE_EQ|A", B_, long_snap(ltp=price), q(price, B_ + timedelta(seconds=3)), True,
                                 B_ + timedelta(seconds=4))
        return rows[0][6], r.finalize_boundary(B_, "x")

    def test_exit_only_never_reenters_and_c_reenters_with_new_linked_id(self):
        for rs, expect in ((B, 0), (C, 1)):
            r = runner(rs)
            _, (p1,) = open_long(r)
            r.on_quote("AAA", bk(104.9, at(10, 2), 100, 900), [], "x", 90)            # book signal 10:02
            r.on_quote("AAA", bk(104.9, at(10, 2, 2), 500, 500, ltt=at(10, 2, 1)), [], "x", 90)
            self.assertTrue(p1["return_frozen"])
            why, opened = self.diamond(r, at(10, 10), 105.0)                           # cooldown to 10:17
            self.assertEqual(opened, [])
            why, opened = self.diamond(r, at(10, 20), 105.2)
            self.assertEqual(len(opened), expect, why)
            if expect:
                p2 = opened[0]
                self.assertEqual((p2["id"], p2["episode"], p2["prior_position_id"]), (p1["id"] + "#2", 2, p1["id"]))
                self.assertEqual((p2["entry_price"], p2["quantity"]), (105.2, 100))
                self.assertTrue(r.calls[p1["id"]]["return_frozen"])

    def test_no_reentry_while_exit_pending(self):
        r = runner(C)
        _, (p1,) = open_long(r)
        r.on_book("AAA", bk(105.0, at(10, 2), 100, 900, ltt=at(10, 1)), at(10, 2), "x")
        self.assertEqual(p1["paper_state"], "EXIT PENDING QUOTE")
        why, opened = self.diamond(r, at(10, 30), 105.3)
        self.assertEqual(opened, [])
        self.assertIn("POSITION_EXISTS", why)

    def test_no_opposite_side_overlap(self):
        r = runner(C)
        (ps,) = open_short(r, at(10, 0))
        inject(r, "BBB", at(10, 30), FAMS)
        rows = r.evaluate_bucket("BBB", "NSE_EQ|B", at(10, 30), long_snap(), q(105.0, at(10, 30, 3)), True, at(10, 30, 4))
        self.assertEqual(r.finalize_boundary(at(10, 30), "x"), [])
        self.assertIn("OPPOSITE_SIDE_POSITION_OPEN", rows[0][6])


class DeskRouting(unittest.TestCase):
    def test_depth_only_update_reaches_tr60_and_not_main(self):
        members = [{"symbol": "AAA", "instrument_key": "NSE_EQ|A", "isin": "X", "core": True}]
        cfg = SimpleNamespace(paper_fallback_qty=100, stale_after_s=90.0)
        desk = Desk(cfg, Ledger(":memory:"), members, [MAIN, B], D, provider_label="test", known_fields=known_fields())
        main, tr = desk.runners
        for r in (main, tr):
            open_long(r)
        clock = {"t": at(10, 2, 1)}
        desk.clock = lambda: clock["t"]
        trade = {"key": "NSE_EQ|A", "ltp": 105.1, "ltt": at(10, 2), "recv": at(10, 2, 0, ), "vtt": 1000, "tbq": 500, "tsq": 500, "i1": []}
        desk.on_quote(dict(trade))
        desk.on_quote(dict(trade, recv=at(10, 2, 1), tbq=100, tsq=900))                # same trade, new book
        ptr = next(iter(tr.positions.values()))
        pm = next(iter(main.positions.values()))
        self.assertEqual(ptr["paper_state"], "EXIT PENDING QUOTE")
        self.assertEqual(pm["paper_state"], "OPEN")



class CausalPricing(unittest.TestCase):
    """GPT review 2026-10-22: an exit may only be priced by a trade that happened AFTER the decision."""

    def setUp(self):
        self.L = Ledger(":memory:")
        self.r = runner(B2, self.L)
        _, (self.p,) = open_long(self.r)

    def test_repro1_pending_exit_never_uses_a_pre_signal_trade(self):
        self.r.on_book("AAA", bk(105.2, at(10, 2), 100, 900, ltt=at(10, 1, 50)), at(10, 2), "x")
        self.assertEqual(self.p["paper_state"], "EXIT PENDING QUOTE")
        self.r.on_quote("AAA", bk(104.9, at(10, 2, 1), 500, 500, ltt=at(10, 1, 55)), [], "x", 90)   # trade before signal
        self.assertFalse(self.p["return_frozen"])
        self.r.on_quote("AAA", bk(104.8, at(10, 2, 3), 500, 500, ltt=at(10, 2, 2)), [], "x", 90)
        self.assertTrue(self.p["return_frozen"])
        self.assertEqual(self.p["exit_price"], 104.8)
        self.assertGreaterEqual(self.p["exit_trade_time"], self.p["exit_signal_time"])

    def test_repro2_same_message_trade_is_a_mark_not_an_execution(self):
        self.r.on_quote("AAA", bk(105.0, at(10, 2), 100, 900, ltt=at(10, 1, 57)), [], "x", 90)
        self.assertFalse(self.p["return_frozen"])
        self.assertEqual(self.p["paper_state"], "EXIT PENDING QUOTE")
        self.assertEqual(self.p["exit_signal_mark"]["ltp"], 105.0)
        self.r.on_quote("AAA", bk(104.95, at(10, 2, 2), 500, 500, ltt=at(10, 2, 1)), [], "x", 90)
        self.assertEqual((self.p["return_frozen"], self.p["exit_price"]), (True, 104.95))

    def test_equal_time_is_not_after_and_full_precision_survives_restart(self):
        sig = at(10, 2) + timedelta(milliseconds=400)
        self.r.on_book("AAA", bk(105.2, sig, 100, 900, ltt=at(10, 1, 50)), sig, "x")
        r2 = runner(B2, self.L)                                                          # restart
        p2 = r2.positions[self.p["id"]]
        self.assertEqual(p2["exit_cutoff"], sig.isoformat())
        r2.on_quote("AAA", bk(104.9, sig + timedelta(milliseconds=600), 500, 500, ltt=sig), [], "x", 90)   # equal
        self.assertFalse(p2["return_frozen"])
        r2.on_quote("AAA", bk(104.85, sig + timedelta(seconds=1), 500, 500, ltt=sig + timedelta(milliseconds=100)), [], "x", 90)
        self.assertTrue(p2["return_frozen"])
        self.assertEqual(p2["exit_price"], 104.85)

    def test_delayed_and_future_trades_are_not_eligible(self):
        self.r.on_book("AAA", bk(105.2, at(10, 2), 100, 900, ltt=at(10, 1, 50)), at(10, 2), "x")
        self.r.on_quote("AAA", bk(104.9, at(10, 2, 9), 500, 500, ltt=at(10, 2, 1)), [], "x", 90)   # 8 s old at receipt
        self.assertFalse(self.p["return_frozen"])
        self.r.on_quote("AAA", bk(104.9, at(10, 2, 10), 500, 500, ltt=at(10, 2, 15)), [], "x", 90)  # 5 s in the future
        self.assertFalse(self.p["return_frozen"])
        self.r.on_quote("AAA", bk(104.7, at(10, 2, 20), 500, 500, ltt=at(10, 2, 19)), [], "x", 90)
        self.assertEqual(self.p["exit_price"], 104.7)

    def test_future_book_observation_is_rejected(self):
        self.r.on_book("AAA", bk(105.2, at(10, 2, 10), 100, 900, ltt=at(10, 1, 50)), at(10, 2), "x")
        self.assertEqual(self.p["paper_state"], "OPEN")
        self.assertEqual(self.p["book_observations"]["future"], 1)

    def test_invalidation_uses_the_evaluation_clock_as_cutoff(self):
        q0 = bk(102.4, at(10, 5, 2), 500, 500)                                           # traded before evaluation
        self.r.health_check("AAA", at(10, 5), long_snap(ltp=102.5), q0, at(10, 5, 3), "x")
        self.assertEqual(self.p["paper_state"], "EXIT PENDING QUOTE")
        self.r.on_quote("AAA", bk(102.3, at(10, 5, 5), 500, 500, ltt=at(10, 5, 4)), [], "x", 90)
        self.assertEqual((self.p["return_frozen"], self.p["exit_price"]), (True, 102.3))
        self.assertIn("TECHNICAL INVALIDATION", self.p["exit_reason"])

    def test_profit_exit_and_counters_reconcile_to_exit_events(self):
        self.r.on_quote("AAA", bk(106.0, at(10, 2), 500, 500), [], "x", 90)
        self.r.on_quote("AAA", bk(106.1, at(10, 3), 100, 900), [], "x", 90)              # book signal in profit
        self.r.on_quote("AAA", bk(106.2, at(10, 3, 2), 500, 500, ltt=at(10, 3, 1)), [], "x", 90)
        self.assertGreater(self.p["booked_pct"], 0)
        s = self.r.summary()
        self.assertEqual((s["book_reversal_signals"], s["book_reversal_exits"], s["technical_invalidation_exits"]), (1, 1, 0))
        rows = self.L.db.execute("SELECT family, status FROM exit_events WHERE position_id=? ORDER BY rowid",
                                 (self.p["id"],)).fetchall()
        self.assertEqual([tuple(r) for r in rows], [("BOOK_REVERSAL_60", "EXIT PENDING QUOTE"),
                                                    ("BOOK_REVERSAL_60", "EXITED")])
        self.assertTrue(self.p["exit_reason"].startswith("BOOK REVERSAL"))



class RestBudgetStatus(unittest.TestCase):
    def test_wait_is_visible_with_reason_and_resume_time(self):
        import threading
        from qtn.upstox import RateLimiter
        lim = RateLimiter(limits=((2, 0.6),))
        lim.wait(); lim.wait()
        self.assertEqual(lim.status()["state"], "OK")
        seen = {}
        th = threading.Thread(target=lim.wait)
        th.start()
        for _ in range(50):
            st = lim.status()
            if st["waiting"]:
                seen = st
                break
            threading.Event().wait(0.01)
        th.join()
        self.assertEqual(seen["state"], "WAITING FOR REST BUDGET")
        self.assertEqual((seen["waiting"]["limit"], seen["waiting"]["window_s"]), (2, 0.6))
        self.assertGreater(seen["waiting"]["resume_in_s"], 0)
        self.assertEqual(lim.status()["state"], "OK")
        self.assertGreater(lim.status()["total_wait_s"], 0)



class SupersededGuard(unittest.TestCase):
    def test_app_refuses_superseded_challenger(self):
        import shutil
        import tempfile
        from qtn.app import Runtime
        from qtn.config import Config
        tmp = tempfile.mkdtemp()
        ch = Path(tmp) / "challengers"
        ch.mkdir()
        shutil.copy(ST / "tr60_exit_v2_1.json", ch)
        env = {"HOME": tmp, "QTN_DATA_DIR": tmp + "/data", "QTN_PROVIDER": "fixture", "UPSTOX_API_KEY": "",
               "UPSTOX_API_SECRET": "", "QTN_RULES_CHALLENGERS": str(ch)}
        Runtime(Config(env))                                    # 2.1 loads
        shutil.copy(ST / "superseded" / "tr60_exit_v2.json", ch)
        with self.assertRaises(RuntimeError) as e:
            Runtime(Config(env))
        self.assertIn("SUPERSEDED", str(e.exception))


if __name__ == "__main__":
    unittest.main()
