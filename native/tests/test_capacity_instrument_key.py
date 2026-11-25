"""Regression (Astra 18 Nov): the Core view must keep instrument_key so core_capacity.annotate can find daily volumes.

Before the fix gems._base/CARRY dropped instrument_key, so every delivery position showed
'UNKNOWN: fewer than 20 completed daily volumes (0)' although the daily cache held the volumes.
"""
import unittest
from datetime import date, datetime, timedelta
from qtn.gems import _base
from qtn.core_capacity import annotate
from qtn.timeutil import IST


def daily(n=25, vol=1_000_000, last=date(2026, 11, 17)):
    return [{'date': last - timedelta(days=i), 'volume': vol, 'close': 1} for i in range(n)]


class InstrumentKeyLineage(unittest.TestCase):
    def raw(self):
        return {'lifecycle_id': 'L1', 'symbol': 'ACUTAAS', 'side': 'long', 'instrument_key': 'NSE_EQ|INE0ACUT',
                'account': 'h:score:delivery_long', 'arm': 'delivery_long', 'entry_price': 4002.9, 'quantity': 100,
                'entry_session': '2026-11-18', 'entry_snapshot': {'m5_vol_sma20': 4030.45}}

    def test_view_row_keeps_instrument_key(self):
        row = _base(self.raw(), datetime(2026, 11, 18, 10, 40, tzinfo=IST))
        self.assertEqual(row.get('instrument_key'), 'NSE_EQ|INE0ACUT')

    def test_delivery_capacity_found_through_view_row(self):
        row = _base(self.raw(), datetime(2026, 11, 18, 10, 40, tzinfo=IST))
        row.update({k: v for k, v in self.raw().items() if k in ('entry_price', 'quantity')})
        v = {'active': [row]}
        annotate(v, {'NSE_EQ|INE0ACUT': daily()})
        cap = v['active'][0]['capacity']
        self.assertEqual(cap['status'], 'ESTIMATE', cap)
        self.assertEqual(cap['inputs']['adv_sessions'], 20)
        self.assertEqual(v['active'][0]['quantity'], 100)   # benchmark quantity untouched


if __name__ == '__main__':
    unittest.main()
