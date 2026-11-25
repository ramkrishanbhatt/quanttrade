"""Partial-exit leg ledger contract (experiment C, NOT ACTIVATED; research module, not wired into the engine):
frozen entry/quantity/initial stop/R, immutable legs, integer quantity conservation with disclosed zero-size legs,
idempotent events across duplicates and restart, causal timestamps, fee allocation, runner stays live, booked returns
immune to post-exit moves, monotonic stops that are never tested against earlier wicks."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.research import partial_legs as L  # noqa: E402

T = "2026-10-27T%s+05:30"


def book(side="long", qty=100, entry=100.0, stop=98.0, fees=None):
    return L.LegBook("P1", side, entry, qty, stop, T % "10:00:00", fee_rate=fees or 0.0)


class Frozen(unittest.TestCase):
    def test_r_and_entry_frozen(self):
        b = book()
        self.assertEqual(b.r_per_share, 2.0)
        with self.assertRaises(AttributeError):
            b.entry_price = 101

    def test_stop_must_be_on_risk_side(self):
        with self.assertRaises(ValueError):
            book(stop=101.0)
        with self.assertRaises(ValueError):
            book(side="short", stop=99.0)
        with self.assertRaises(ValueError):
            book(qty=0)


class Conservation(unittest.TestCase):
    def test_deterministic_floor_and_runner_live(self):
        b = book(qty=7)
        leg = b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")
        self.assertEqual(leg["quantity"], 3)                        # floor(7*0.5)
        self.assertEqual(b.remaining, 4)
        self.assertFalse(b.closed)
        self.assertAlmostEqual(b.booked_pnl(), 6.0)                  # only the closed leg is booked
        self.assertAlmostEqual(b.unrealised_pnl(103.0), 12.0)         # runner valued separately

    def test_zero_size_leg_is_disclosed_not_dropped(self):
        b = book(qty=1)
        leg = b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")
        self.assertEqual(leg["quantity"], 0)
        self.assertEqual(leg["status"], "ZERO_SIZE")
        self.assertEqual(b.remaining, 1)
        self.assertEqual(len(b.legs), 1)

    def test_final_leg_takes_remainder_and_sum_conserves(self):
        b = book(qty=7)
        b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")
        b.book_leg("T2", "T2", 0.25, 104.0, T % "10:10:00")
        b.book_leg("X", "STOP", None, 101.0, T % "10:20:00")         # None = close the remainder
        self.assertTrue(b.closed)
        self.assertEqual(sum(l["quantity"] for l in b.legs), 7)
        with self.assertRaises(ValueError):
            b.book_leg("X2", "STOP", None, 100.0, T % "10:21:00")


class Idempotency(unittest.TestCase):
    def test_duplicate_event_returns_same_leg(self):
        b = book()
        a = b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")
        again = b.book_leg("T1", "T1", 0.5, 102.5, T % "10:05:01")   # duplicate feed: price ignored
        self.assertEqual(a, again)
        self.assertEqual(len(b.legs), 1)
        self.assertEqual(b.remaining, 50)

    def test_restart_round_trip_then_replay(self):
        b = book(fees=0.0005)
        b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")
        r = L.LegBook.from_json(b.to_json())
        r.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")            # replay after restart
        self.assertEqual(r.to_json(), b.to_json())

    def test_legs_are_immutable(self):
        b = book()
        b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")
        with self.assertRaises(TypeError):
            b.legs[0]["price"] = 1


class Causality(unittest.TestCase):
    def test_no_leg_before_entry_or_previous_leg(self):
        b = book()
        with self.assertRaises(ValueError):
            b.book_leg("T0", "T1", 0.5, 102.0, T % "09:59:59")
        b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")
        with self.assertRaises(ValueError):
            b.book_leg("T2", "T2", 0.25, 104.0, T % "10:04:00")

    def test_unavailable_quote_books_nothing(self):
        b = book()
        leg = b.book_leg("T1", "T1", 0.5, None, T % "10:05:00")
        self.assertEqual(leg["status"], "PENDING_QUOTE")
        self.assertEqual(b.remaining, 100)
        self.assertEqual(b.booked_pnl(), 0.0)


class Fees(unittest.TestCase):
    def test_entry_fee_allocated_and_conserved(self):
        b = book(qty=3, fees=0.001)                                   # entry fee 0.30 on 300 notional
        b.book_leg("T1", "T1", 0.34, 110.0, T % "10:05:00")          # 1 share
        b.book_leg("X", "TIME", None, 90.0, T % "15:20:00")          # 2 shares
        legs = b.legs
        self.assertAlmostEqual(sum(l["entry_fee"] for l in legs), 0.30, places=9)
        self.assertAlmostEqual(legs[0]["exit_fee"], 0.11, places=9)
        self.assertAlmostEqual(b.booked_pnl(), (10 - 20) - 0.30 - 0.11 - 0.18, places=9)


class AfterClose(unittest.TestCase):
    def test_post_exit_move_cannot_change_booked(self):
        b = book()
        b.book_leg("X", "STOP", None, 99.0, T % "10:20:00")
        before = b.booked_pnl()
        self.assertEqual(b.unrealised_pnl(150.0), 0.0)
        self.assertEqual(b.booked_pnl(), before)

    def test_short_symmetry(self):
        b = book(side="short", stop=102.0)
        b.book_leg("T1", "T1", 0.5, 98.0, T % "10:05:00")
        self.assertAlmostEqual(b.booked_pnl(), 100.0)
        self.assertAlmostEqual(b.unrealised_pnl(99.0), 50.0)


class Stops(unittest.TestCase):
    def test_monotonic_trail(self):
        b = book()
        b.move_stop(99.0, T % "10:05:00")
        with self.assertRaises(ValueError):
            b.move_stop(98.5, T % "10:06:00")
        s = book(side="short", stop=102.0)
        s.move_stop(101.0, T % "10:05:00")
        with self.assertRaises(ValueError):
            s.move_stop(101.5, T % "10:06:00")

    def test_tightened_stop_ignores_earlier_wick(self):
        b = book()
        b.move_stop(100.2, T % "10:05:00")                            # breakeven-plus after T1
        self.assertIsNone(b.stop_hit(T % "10:04:00", low=99.0, high=101.0, open_=100.5))   # earlier bar
        hit = b.stop_hit(T % "10:06:00", low=100.0, high=101.0, open_=100.5)
        self.assertEqual(hit["price"], 100.2)

    def test_gap_through_stop_fills_at_open(self):
        b = book()
        hit = b.stop_hit(T % "10:06:00", low=96.0, high=97.0, open_=96.5)
        self.assertEqual((hit["price"], hit["basis"]), (96.5, "GAP THROUGH STOP - OPEN"))

    def test_same_bar_stop_and_target_is_ambiguous_stop_first(self):
        b = book()
        hit = b.stop_hit(T % "10:06:00", low=97.5, high=104.0, open_=100.0, target=103.0)
        self.assertTrue(hit["ambiguous"])
        self.assertEqual(hit["price"], 98.0)

    def test_breakeven_is_not_riskless(self):
        b = book(fees=0.0005)
        b.move_stop(100.0, T % "10:05:00")
        b.book_leg("X", "STOP", None, 99.9, T % "10:06:00")          # slippage below breakeven
        self.assertLess(b.booked_pnl(), 0)


class Lifecycle(unittest.TestCase):
    """2026-10-27 consolidation, item 8: explicit parent state, explicit pending exits, linked re-entry."""

    def test_parent_closes_only_at_zero_remaining(self):
        b = book(qty=10)
        self.assertEqual(b.status, "OPEN")
        b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")
        self.assertEqual(b.status, "PARTIAL")
        b.book_leg("RUN", "STOP", None, 101.0, T % "10:30:00")
        self.assertEqual((b.status, b.remaining), ("CLOSED", 0))

    def test_zero_size_leg_does_not_close_parent(self):
        b = book(qty=1)
        b.book_leg("T1", "T1", 0.5, 102.0, T % "10:05:00")   # floor(0.5) = 0
        self.assertEqual(b.status, "OPEN")

    def test_pending_exit_is_explicit_and_resolvable(self):
        b = book(qty=10)
        b.book_leg("STOP1", "STOP", None, None, T % "10:05:00")
        self.assertEqual(b.status, "PENDING_EXIT")
        self.assertEqual([l["event_id"] for l in b.pending_exits], ["STOP1"])
        b.book_leg("STOP1", "STOP", None, 97.5, T % "10:06:00")
        self.assertEqual((b.status, b.pending_exits), ("CLOSED", ()))

    def test_pending_exit_survives_restart_and_still_books(self):
        b = book(qty=10)
        b.book_leg("STOP1", "STOP", None, None, T % "10:05:00")
        r = L.LegBook.from_json(b.to_json())
        self.assertEqual(r.status, "PENDING_EXIT")
        leg = r.book_leg("STOP1", "STOP", None, 97.5, T % "10:06:00")
        self.assertEqual((leg["status"], leg["quantity"], r.status), ("BOOKED", 10, "CLOSED"))

    def test_reentry_is_a_new_linked_lifecycle(self):
        b = book(qty=10)
        b.book_leg("X", "STOP", None, 98.0, T % "10:10:00")
        before = b.to_json()
        n = b.reenter("P2", 99.0, 20, 97.5, T % "10:20:00")
        self.assertEqual((n.position_id, n.previous_position_id, n.lifecycle_seq), ("P2", "P1", 2))
        self.assertEqual((n.quantity, n.entry_price, n.status), (20, 99.0, "OPEN"))
        self.assertEqual(b.to_json(), before)                  # the closed parent is never reopened or edited
        self.assertEqual(L.LegBook.from_json(n.to_json()).previous_position_id, "P1")

    def test_reentry_refused_while_open_or_before_last_exit(self):
        b = book(qty=10)
        with self.assertRaises(ValueError):
            b.reenter("P2", 99.0, 10, 97.5, T % "10:20:00")
        b.book_leg("X", "STOP", None, 98.0, T % "10:10:00")
        with self.assertRaises(ValueError):
            b.reenter("P2", 99.0, 10, 97.5, T % "10:09:00")
        with self.assertRaises(ValueError):
            b.reenter("P1", 99.0, 10, 97.5, T % "10:20:00")   # a re-entry needs its own identity

    def test_old_json_without_lifecycle_fields_loads(self):
        b = book()
        import json
        d = json.loads(b.to_json())
        for k in ("previous_position_id", "lifecycle_seq"):
            d["frozen"].pop(k, None)
        r = L.LegBook.from_json(json.dumps(d))
        self.assertEqual((r.previous_position_id, r.lifecycle_seq), (None, 1))


if __name__ == "__main__":
    unittest.main()
