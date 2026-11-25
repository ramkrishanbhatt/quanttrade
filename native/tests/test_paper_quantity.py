"""Prospective unlimited-cash PAPER sizing: integer volume targets, never guaranteed fills."""
import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from qtn.paper_quantity import ID, decision, load_policy

NOW = datetime(2026, 11, 19, 5, 0, tzinfo=timezone.utc)


def row(n=1234, delivery=7404):
    return {'as_of': NOW.isoformat(), 'lot_size': 1, 'stale': False,
            'horizons': {h: {'status': 'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL',
                             'liquidity_ceiling': v, 'window_minutes': w}
                         for h, v, w in [('intraday', n, 5), ('delivery', delivery, 30)]}}


class Sizing(unittest.TestCase):
    def test_large_size_has_no_cash_cap(self):
        d = decision(row(1_000_000), 'intraday', NOW)
        self.assertEqual(d['quantity'], 1_000_000)
        self.assertEqual(d['cash_limit'], None)
        self.assertEqual(d['policy'], ID)

    def test_horizons_are_distinct(self):
        self.assertEqual(decision(row(), 'intraday', NOW)['quantity'], 1234)
        self.assertEqual(decision(row(), 'delivery', NOW)['quantity'], 7404)

    def test_unknown_or_stale_never_falls_back_to_100(self):
        for r in [None, {}, dict(row(), stale=True), dict(row(), as_of=(NOW-timedelta(minutes=2)).isoformat())]:
            with self.subTest(r=r):
                self.assertIsNone(decision(r, 'intraday', NOW)['quantity'])

    def test_non_integer_zero_bool_and_unverified_lot_are_refused(self):
        for n in [1.5, True, 0, -3, None]:
            self.assertIsNone(decision(row(n), 'intraday', NOW)['quantity'])
        self.assertIsNone(decision(dict(row(), lot_size=None), 'intraday', NOW)['quantity'])
        self.assertIsNone(decision(dict(row(1234), lot_size=10), 'intraday', NOW)['quantity'])

    def test_future_capacity_is_refused_and_input_unchanged(self):
        r = dict(row(), as_of=(NOW+timedelta(seconds=1)).isoformat())
        before = copy.deepcopy(r)
        self.assertIsNone(decision(r, 'intraday', NOW)['quantity'])
        self.assertEqual(r, before)

    def test_policy_is_prospective_and_invalid_policy_fails_closed(self):
        d = Path(tempfile.mkdtemp())
        self.assertIsNone(load_policy(NOW, d))
        (d/'paper_sizing_policy.json').write_text(json.dumps({'enabled': True, 'id': ID, 'effective_from': '2026-11-19'}))
        self.assertEqual(load_policy(NOW, d)['id'], ID)
        self.assertIsNone(load_policy(NOW-timedelta(days=1), d))
        (d/'paper_sizing_policy.json').write_text('{broken')
        self.assertTrue(load_policy(NOW, d)['error'])


    def test_remote_batches_escape_symbols_and_keep_partial_success(self):
        from unittest.mock import patch
        from io import BytesIO
        from urllib.parse import urlparse, parse_qs
        from qtn.paper_quantity import RemoteSizer
        urls=[]
        def fetch(url,timeout):
            urls.append(url)
            if len(urls)==2:raise TimeoutError('test')
            names=parse_qs(urlparse(url).query)['symbols'][0].split(',')
            return BytesIO(json.dumps({'rows':{x:row() for x in names},'policy':{'id':'test'}}).encode())
        symbols=['M&M']+['S%03d'%i for i in range(200)]
        with patch('qtn.paper_quantity.urlopen',side_effect=fetch):
            remote=RemoteSizer(symbols,NOW,{'id':ID})
        self.assertEqual(len(urls),2)
        self.assertIn('M%26M',urls[0])
        self.assertEqual(remote('M&M','intraday',NOW)['quantity'],1234)
        self.assertIsNone(remote('S199','intraday',NOW)['quantity'])
        self.assertIsNone(remote('M&M','intraday',NOW+timedelta(seconds=61))['quantity'])


class NativeEntrySizing(unittest.TestCase):
    def runner(self):
        from qtn.engine import StrategyRunner
        from qtn.ledger import Ledger
        from tests.test_engine import MAIN, D
        return StrategyRunner(MAIN, Ledger(':memory:'), D)

    def test_new_native_entry_uses_target_and_exit_freezes_original_quantity(self):
        # Contract changed by review fix R1: the boundary reserves; the fill is a LATER trade.
        from tests.test_review_p1 import open_long, q, at
        r = self.runner()
        known = at(10, 0, 4)
        r.quantity_sizer = lambda *a: decision(dict(row(12345), as_of=known.isoformat()), 'intraday', known)
        _, opened = open_long(r)
        self.assertEqual(opened, [])
        r.on_quote('AAA', q(105.1, at(10, 0, 6)), [], 'x', 90)
        (p,) = r.positions.values()
        self.assertEqual(p['quantity'], 12345)
        self.assertEqual(r.calls[p['id']]['quantity'], 12345)
        r.quantity_sizer = lambda *a: decision(row(99999), 'intraday', NOW)
        r.on_quote('AAA', q(p['initial_stop']-1, at(10, 1)), [], 'x', 90)
        self.assertTrue(p['return_frozen'])
        self.assertEqual(p['quantity'], 12345)

    def test_unknown_blocks_native_entry_without_changing_legacy_default(self):
        from tests.test_review_p1 import open_long
        r = self.runner()
        r.quantity_sizer = lambda *a: decision(None, 'intraday', NOW)
        _, opened = open_long(r)
        self.assertEqual(opened, [])
        self.assertEqual(r.positions, {})
        old = self.runner()
        _, (p,) = open_long(old)
        self.assertEqual(p['quantity'], 100)
        self.assertNotIn('paper_quantity', p)

    # Core and MAST sizing moved to the separately identified wrappers (qtn/core_sized.py, qtn/mast_sized.py) by the
    # owner decision of 19 Nov (Core V1.1 identity files byte-identical). Their tests live in test_paper_quantity_fix.py.


if __name__ == '__main__':
    unittest.main()
