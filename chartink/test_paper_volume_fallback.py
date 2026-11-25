"""Owner 20 Nov: PAPER fallback quantity (owner-set, e.g. 10) ONLY when Native reports volume unavailable.
Chartink side: RemoteSizer (paper bridge + MAST) and the paper-bridge reservation path. paper_quantity.py is
byte-identical to Native's copy (checked at merge time)."""
import json
import sqlite3
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import patch

import paper_quantity as pq
import paper_reservation as PR

NOW = datetime.fromisoformat('2026-11-20T05:00:00+00:00')
Q = 10
POLICY = {'id': pq.ID, 'enabled': True, 'missing_volume_fallback_quantity': Q}


def missing_volume_row(at=NOW, **kw):
    r = {'symbol': 'AAA', 'as_of': at.isoformat(), 'lot_size': 1, 'stale': True, 'stale_reason': 'no completed 5m bar',
         'feed_current': True, 'volume_reference_missing': True,
         'horizons': {h: {'status': 'UNKNOWN', 'liquidity_ceiling': None, 'window_minutes': w,
                          'missing': ['entry_volume', 'exit_volume', 'daily_volume']}
                      for h, w in (('intraday', 5), ('delivery', 30))}}
    r.update(kw)
    return r


def remote(rows, policy=POLICY):
    with patch.object(pq, 'urlopen', return_value=BytesIO(json.dumps({'rows': rows}).encode())):
        return pq.RemoteSizer(list(rows), NOW, policy)


class ChartinkVolumeFallback(unittest.TestCase):
    def test_remote_sizer_uses_owner_quantity_only_for_missing_volume(self):
        s = remote({'AAA': missing_volume_row()})
        d = s('AAA', 'intraday', NOW)
        self.assertEqual((d['quantity'], d['status'], d['fallback']), (Q, 'FALLBACK_PAPER_TARGET', True))
        self.assertIsNone(remote({'AAA': missing_volume_row()}, {'id': pq.ID, 'enabled': True})('AAA', 'intraday', NOW)['quantity'])
        self.assertIsNone(remote({'AAA': missing_volume_row(feed_current=False)})('AAA', 'intraday', NOW)['quantity'])
        self.assertIsNone(remote({'AAA': missing_volume_row(lot_size=None)})('AAA', 'intraday', NOW)['quantity'])
        self.assertIsNone(remote({})('AAA', 'intraday', NOW)['quantity'])            # row missing from Native

    def test_paper_bridge_reservation_is_sized_with_fallback_and_fills_only_on_a_later_trade(self):
        db = sqlite3.connect(':memory:')
        PR.reserve(db, '2026-11-20', 'h1', 'long', 'AAA', NOW.isoformat(), {'symbol': 'AAA', 'entry': 100.0})
        info = PR.size_pending(db, lambda syms, t: remote({'AAA': missing_volume_row()}), clock=lambda: NOW)
        self.assertEqual((info['sized'], info['unknown']), (1, 0))
        payload = json.loads(db.execute('SELECT payload FROM %s' % PR.TABLE).fetchone()[0])
        self.assertEqual(payload['paper_quantity']['quantity'], Q)
        self.assertTrue(payload['paper_quantity']['fallback'])
        self.assertFalse(pq.fill_ok(payload['paper_quantity'], NOW)[0])
        self.assertTrue(pq.fill_ok(payload['paper_quantity'], NOW + timedelta(seconds=5))[0])

    def test_without_the_policy_key_the_bridge_still_blocks(self):
        db = sqlite3.connect(':memory:')
        PR.reserve(db, '2026-11-20', 'h1', 'long', 'AAA', NOW.isoformat(), {'symbol': 'AAA', 'entry': 100.0})
        info = PR.size_pending(db, lambda syms, t: remote({'AAA': missing_volume_row()}, {'id': pq.ID, 'enabled': True}),
                               clock=lambda: NOW)
        self.assertEqual((info['sized'], info['unknown']), (0, 1))


if __name__ == '__main__':
    unittest.main()
