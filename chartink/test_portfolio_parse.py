"""Axis Direct holdings parser: both the old (₹-prefixed LTP / Avg Price) and the 2026-11-03 layout (plain numbers),
and a shifted layout is still rejected instead of parsed as holdings. Synthetic numbers only."""
import unittest
from unittest import mock

import quanttrade_engine as q

HEAD = ["Scrip Name", "LTP", "Qty", "Avg Price", "Invested Value", "Current Value", "Overall P&L", "Today's P&L"]


def snap(lines):
    return {"body_text": "\n".join(HEAD + lines)}


NEW = ["AAA", "100.50", "10", "90.25", "₹902.50", "1,005.00", "+102.50", "(11.36%)", "+5.00", "(0.50%)",
       "BBB&C", "2,000.00", "3", "2,100.0", "₹6,300.00", "6,000.00", "-300.00", "(-4.76%)", "-12.00", "(-0.20%)"]
OLD = ["AAA", "₹100.50", "10", "₹90.25", "₹902.50", "1,005.00", "+102.50", "(11.36%)", "+5.00", "(0.50%)"]


class PortfolioParse(unittest.TestCase):
    def parse(self, lines):
        with mock.patch.object(q, "latest_snapshot", return_value=snap(lines)):
            return q.parse_portfolio()

    def test_new_layout_without_rupee_prefix(self):
        rows = self.parse(NEW)
        self.assertEqual([r["symbol"] for r in rows], ["AAA", "BBB&C"])
        self.assertEqual(rows[1]["average_price"], "2,100.0")
        self.assertEqual(rows[1]["broker_ltp"], "2,000.00")
        self.assertEqual(rows[0]["quantity"], "10")

    def test_old_layout_still_parses(self):
        rows = self.parse(OLD)
        self.assertEqual(rows[0]["average_price"], "90.25")
        self.assertEqual(rows[0]["broker_ltp"], "100.50")

    def test_shifted_layout_rejected(self):
        # an order-page / shifted layout: quantity is a label, percent is not bracketed -> no holdings invented
        self.assertEqual(self.parse(["AAA", "100.50", "DELIVERY", "90.25", "₹902.50", "1,005.00", "+102.50", "11%", "+5", "1%"]), [])


if __name__ == "__main__":
    unittest.main()
