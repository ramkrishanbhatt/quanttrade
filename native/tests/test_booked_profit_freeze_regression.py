"""Synthetic, in-memory regressions: post-exit quotes cannot rewrite booked P/L."""
import unittest
from tests.test_tr60 import B, runner, open_short, bk
from tests.test_review_p1 import open_long, at


class BookedProfitFreeze(unittest.TestCase):
    def test_long_and_short_profit_remains_frozen_after_adverse_quotes_and_restart(self):
        for side, opener, exit_price, adverse, recovered in (
            ('long', open_long, 107.0, 98.0, 110.0),
            ('short', open_short, 93.0, 102.0, 90.0),
        ):
            with self.subTest(side=side):
                r = runner(B)
                opened = opener(r)
                p = opened[1][0] if side == 'long' else opened[0]
                r._freeze(p, exit_price, at(12, 0), 'TEST EXIT', 'SYNTHETIC', 'test')
                fields = ('quantity', 'entry_price', 'entry_time', 'exit_price', 'exit_time',
                          'booked_pnl', 'booked_pct', 'return_pct')
                frozen = {k: p[k] for k in fields}
                self.assertGreater(p['booked_pct'], 0)
                for minute, price in ((1, adverse), (2, recovered)):
                    r.on_quote(p['symbol'], bk(price, at(12, minute), 500, 500), [], 'test', 90)
                    self.assertEqual({k: p[k] for k in fields}, frozen)
                    self.assertEqual(p['ltp'], price)
                restored = runner(B, r.ledger).positions[p['id']]
                self.assertEqual({k: restored[k] for k in fields}, frozen)
                self.assertTrue(restored['return_frozen'])


if __name__ == '__main__':
    unittest.main()
