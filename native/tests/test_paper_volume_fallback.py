"""Owner 20 Nov: PAPER fallback quantity (owner-set, e.g. 10 shares) ONLY when volume is unavailable.

Design and most cases follow the in-progress Codex draft of the same name (qtn_worktrees/paper-volume-fallback-20261120);
quantity is not hard-coded: it comes from policy key missing_volume_fallback_quantity (absent -> block, as before).
"""
import copy
import json
import tempfile
import threading
import unittest
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from qtn import paper_quantity as pq
from qtn.liquidity_capacity import instrument_capacity
from tests.test_paper_quantity import NOW, row

Q = 10
POLICY = {'id': pq.ID, 'enabled': True, 'missing_volume_fallback_quantity': Q}
MEMBER = {'symbol': 'AAA', 'instrument_key': 'NSE_EQ|A', 'instrument_type': 'EQ', 'lot_size': 1}


def unknown(at=NOW):
    """Live feed, but no completed 5m bars / daily history: volume inputs genuinely missing."""
    r = instrument_capacity(MEMBER, [], [], at, at.date())
    r.update(stale=True, stale_reason='no completed 5m bar', feed_current=True, volume_reference_missing=True)
    return r


class VolumeFallback(unittest.TestCase):
    def test_missing_volume_uses_owner_quantity_both_horizons_with_honest_lineage(self):
        r = unknown(); before = copy.deepcopy(r)
        for horizon in pq.HORIZONS:
            d = pq.decision(r, horizon, NOW, symbol='AAA', fallback_quantity=Q)
            self.assertEqual((d['quantity'], d['status']), (Q, 'FALLBACK_PAPER_TARGET'))
            self.assertIs(d['fallback'], True)
            self.assertIn('volume unavailable', d['basis'].lower())
            self.assertIn(str(Q), d['basis'])
            self.assertIsNone(d['modelled_liquidity_ceiling'])
            self.assertTrue(d['fallback_reason'])
        self.assertEqual(r, before)

    def test_off_unless_configured_and_modelled_or_zero_sizes_unchanged(self):
        self.assertIsNone(pq.decision(unknown(), 'intraday', NOW)['quantity'])
        self.assertEqual(pq.decision(row(4321), 'intraday', NOW, fallback_quantity=Q)['quantity'], 4321)
        self.assertIsNone(pq.decision(row(0), 'intraday', NOW, fallback_quantity=Q)['quantity'])

    def test_stale_feed_unknown_instrument_malformed_and_out_of_window_data_still_block(self):
        bad = [None, {}, [], dict(unknown(), feed_current=False), dict(unknown(), volume_reference_missing=False),
               dict(unknown(), lot_size=None), dict(unknown(), symbol='OTHER'),
               dict(unknown(), as_of=(NOW + timedelta(seconds=1)).isoformat()),
               dict(unknown(), as_of=(NOW - timedelta(seconds=61)).isoformat())]
        for r in bad:
            with self.subTest(r=str(r)[:60]):
                self.assertIsNone(pq.decision(r, 'intraday', NOW, symbol='AAA', fallback_quantity=Q)['quantity'])
        etf = instrument_capacity(dict(MEMBER, instrument_type='FUT'), [], [], NOW, NOW.date())
        etf.update(stale=True, feed_current=True, volume_reference_missing=True)
        self.assertIsNone(pq.decision(etf, 'intraday', NOW, fallback_quantity=Q)['quantity'])

    def test_errors_other_than_missing_volume_never_fall_back(self):
        for error in ('bad policy', 'capacity transport failed'):
            self.assertIsNone(pq.decision(unknown(), 'intraday', NOW, error, fallback_quantity=Q)['quantity'])
        r = unknown(); r['horizons']['intraday']['missing'] = ['participation']
        self.assertIsNone(pq.decision(r, 'intraday', NOW, fallback_quantity=Q)['quantity'])
        r = unknown(); r['horizons']['intraday']['error'] = 'x'
        self.assertIsNone(pq.decision(r, 'intraday', NOW, fallback_quantity=Q)['quantity'])

    def test_invalid_fallback_values_are_ignored_by_decision_and_rejected_by_policy(self):
        for v in (0, -10, True, 10.0, '10', None):
            with self.subTest(v=v):
                self.assertIsNone(pq.decision(unknown(), 'intraday', NOW, fallback_quantity=v)['quantity'])
        with tempfile.TemporaryDirectory() as d:
            base = {'id': pq.ID, 'enabled': True, 'effective_from': '2026-11-19'}
            for v, ok in ((10, True), (1000, True), (0, False), ('10', False), (True, False)):
                Path(d, 'paper_sizing_policy.json').write_text(json.dumps(dict(base, missing_volume_fallback_quantity=v)))
                p = pq.load_policy(NOW, d)
                self.assertEqual('error' not in p, ok, (v, p))
            Path(d, 'paper_sizing_policy.json').write_text(json.dumps(base))
            self.assertNotIn('missing_volume_fallback_quantity', pq.load_policy(NOW, d))

    def test_native_and_remote_sizers_read_the_policy(self):
        desk = NS(clock=lambda: NOW, session=NOW.date(), feed_state='FIXTURE', by_symbol={'AAA': MEMBER},
                  bars={'NSE_EQ|A': NS(aggregate=lambda *a: ([], []))}, daily={}, lock=threading.RLock())
        self.assertEqual(pq.NativeSizer(desk, POLICY)('AAA', 'intraday', NOW)['quantity'], Q)
        no_fb = {'id': pq.ID, 'enabled': True}
        self.assertIsNone(pq.NativeSizer(desk, no_fb)('AAA', 'intraday', NOW)['quantity'])
        with patch.object(pq, 'urlopen', return_value=BytesIO(json.dumps({'rows': {'AAA': unknown()}}).encode())):
            remote = pq.RemoteSizer(['AAA'], NOW, POLICY)
        self.assertEqual(remote('AAA', 'delivery', NOW)['quantity'], Q)

    def test_capacity_snapshot_tells_missing_volume_apart_from_a_stale_feed(self):
        from qtn import liquidity_capacity as lc
        desk = NS(by_symbol={'AAA': MEMBER}, bars={'NSE_EQ|A': NS(aggregate=lambda *a: ([], []))}, daily={},
                  lock=threading.RLock(), session=NOW.date(), feed_state='LIVE')
        for fresh, why in ((True, None), (False, 'feed not live')):
            with self.subTest(fresh=fresh), patch.object(lc, 'feed_freshness', return_value=(fresh, why)), \
                    patch.object(lc, 'native_refs', return_value={}):
                r = lc.snapshot(desk, ['AAA'], NOW)['rows']['AAA']
                self.assertEqual((r['feed_current'], r['volume_reference_missing']), (fresh, True))
                d = pq.decision(r, 'intraday', NOW, fallback_quantity=Q)
                self.assertEqual(d['quantity'], Q if fresh else None)

    def test_fallback_still_waits_for_a_later_trade(self):
        d = pq.decision(unknown(), 'intraday', NOW, fallback_quantity=Q)
        self.assertFalse(pq.fill_ok(d, NOW)[0])
        self.assertTrue(pq.fill_ok(d, NOW + timedelta(seconds=1))[0])
        self.assertFalse(pq.fill_ok(d, NOW + timedelta(seconds=61))[0])

    def test_native_entry_uses_fallback_and_keeps_frozen_quantity_on_exit(self):
        from qtn.engine import StrategyRunner
        from qtn.ledger import Ledger
        from tests.test_engine import MAIN, D
        from tests.test_review_p1 import open_long, q, at
        runner = StrategyRunner(MAIN, Ledger(':memory:'), D)
        known = at(10, 0, 5)
        runner.quantity_sizer = lambda *a: pq.decision(unknown(known), 'intraday', known, fallback_quantity=Q)
        open_long(runner)
        runner.on_quote('AAA', q(105.1, at(10, 0, 6)), [], 'x', 90)
        (p,) = runner.positions.values()
        self.assertEqual(p['quantity'], Q)
        self.assertTrue(p['paper_quantity']['fallback'])
        runner.on_quote('AAA', q(p['initial_stop'] - 1, at(10, 1)), [], 'x', 90)
        self.assertTrue(p['return_frozen'])
        self.assertEqual(p['quantity'], Q)


if __name__ == '__main__':
    unittest.main()
