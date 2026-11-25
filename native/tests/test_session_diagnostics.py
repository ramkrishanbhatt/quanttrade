"""Read-only session diagnostics (2026-10-27 independent review): notional-weighted vs equal-notional returns kept
apart, unresolved positions never counted as realised, concentration and drawdown disclosed, and uncertainty
clustered by session (one session gives no standard error)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.research import session_diagnostics as D  # noqa: E402


def pos(sym, px, booked, qty=100, side="long", frozen=True, t_in="10:00:00", t_out="11:00:00", mfe=None, cost=0.0,
        day="2026-10-27"):
    p = {"session_date": day, "symbol": sym, "side": side, "entry_price": px, "quantity": qty,
         "entry_time": "%sT%s+05:30" % (day, t_in), "return_frozen": frozen, "paper_state": "EXITED" if frozen else "OPEN",
         "mfe_pct": mfe, "modeled_costs": {"total": cost}}
    if frozen:
        p.update(booked_pct=booked, booked_pnl=px * qty * booked / 100, exit_time="%sT%s+05:30" % (day, t_out))
    return p


class Summary(unittest.TestCase):
    def setUp(self):
        # one huge-notional small-% loser dominates the rupee result; equal-notional mean is positive
        self.P = [pos("BIG", 45000, -0.9, t_out="14:00:00", mfe=0.4, cost=500), pos("A", 100, 2.0, mfe=3.0, cost=10),
                  pos("B", 200, 1.0, mfe=1.5, cost=10), pos("C", 300, -0.5, t_out="10:00:30", mfe=0.1, cost=10),
                  pos("OPEN", 500, None, frozen=False)]

    def test_weighted_and_equal_notional_are_separate(self):
        s = D.summarize(self.P)
        self.assertEqual((s["n"], s["exited"], s["unresolved"]), (5, 4, 1))
        notional = 4500000 + 10000 + 20000 + 30000
        pnl = -40500 + 200 + 200 - 150
        self.assertAlmostEqual(s["gross_weighted_pct"], 100 * pnl / notional, places=6)
        self.assertAlmostEqual(s["net_weighted_pct"], 100 * (pnl - 530) / notional, places=6)
        self.assertAlmostEqual(s["equal_notional_mean_pct"], (-0.9 + 2.0 + 1.0 - 0.5) / 4, places=6)
        self.assertAlmostEqual(s["payoff_ratio"], 1.5 / 0.7, places=6)
        self.assertEqual(s["turnover_inr"], notional)

    def test_unresolved_never_realised(self):
        s = D.summarize(self.P)
        self.assertNotIn("OPEN", [r["symbol"] for r in s["worst"]])
        self.assertEqual(s["unresolved_symbols"], ["OPEN"])

    def test_concentration_and_drawdown(self):
        s = D.summarize(self.P)
        self.assertEqual(s["worst"][0]["symbol"], "BIG")
        self.assertAlmostEqual(s["pnl_ex_worst_inr"], 250.0, places=6)
        self.assertGreater(s["top1_notional_share_pct"], 95)
        # cumulative booked P/L by exit time: C(-150 @10:00:30), A,B(+400 @11:00), BIG(-40500 @14:00)
        self.assertAlmostEqual(s["max_drawdown_inr"], 40500.0, places=6)

    def test_hold_and_giveback(self):
        s = D.summarize(self.P)
        self.assertEqual(s["exits_under_1min"], 1)
        self.assertAlmostEqual(s["median_mfe_giveback_pp"], 0.8, places=6)   # MFE - booked: 1.3, 1.0, 0.5, 0.6

    def test_short_side_sign(self):
        s = D.summarize([pos("S", 100, 1.0, side="short")])
        self.assertAlmostEqual(s["gross_weighted_pct"], 1.0, places=6)

    def test_empty(self):
        s = D.summarize([pos("OPEN", 500, None, frozen=False)])
        self.assertIsNone(s["gross_weighted_pct"])
        self.assertIsNone(s["payoff_ratio"])


class Clustered(unittest.TestCase):
    def test_single_session_has_no_standard_error(self):
        c = D.clustered({"2026-10-27": {"gross_weighted_pct": -0.07}})
        self.assertEqual(c["sessions"], 1)
        self.assertIsNone(c["se_pp"])
        self.assertEqual(c["verdict"], "INSUFFICIENT SESSIONS")

    def test_session_is_the_unit(self):
        c = D.clustered({"a": {"gross_weighted_pct": 0.1}, "b": {"gross_weighted_pct": -0.1},
                         "c": {"gross_weighted_pct": 0.3}, "d": {"gross_weighted_pct": None}})
        self.assertEqual(c["sessions"], 3)
        self.assertAlmostEqual(c["mean_pp"], 0.1, places=6)
        self.assertAlmostEqual(c["se_pp"], 0.2 / 3 ** 0.5, places=6)


if __name__ == "__main__":
    unittest.main()
