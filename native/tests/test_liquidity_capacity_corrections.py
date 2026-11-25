"""Astra review 18 Nov (R1, R4, proxy label): regressions reproduced first, then fixed. Display-only service."""
import threading, unittest
from datetime import date, timedelta
from types import SimpleNamespace

from qtn.liquidity_capacity import POLICY, eod_table, feed_freshness, instrument_capacity, snapshot
from tests.test_liquidity_capacity import AS_OF, MEMBER, SESSION, bars, daily


class IB:
    def __init__(self, b): self.b = b
    def aggregate(self, *a): return self.b, None


FRESH_QUOTES = {'k': {'recv': AS_OF - timedelta(seconds=5)}}


def desk(feed='STREAMING', b=None, session=SESSION, quotes=FRESH_QUOTES, cfg=SimpleNamespace(stale_after_s=90),
         live_since=AS_OF.replace(hour=9, minute=21), **kw):
    # a real Desk always carries quotes, cfg and live_since (round-2 F1: a missing one is not CURRENT)
    return SimpleNamespace(by_symbol={'UNIONBANK': MEMBER}, runners=[], feed_state=feed, lock=threading.RLock(),
                           bars={MEMBER['instrument_key']: IB(bars() if b is None else b)},
                           daily={MEMBER['instrument_key']: daily()}, session=session, quotes=quotes, cfg=cfg,
                           live_since=live_since, **kw)


def row(d, now=AS_OF):
    return snapshot(d, ['UNIONBANK'], now)['rows']['UNIONBANK']


class R1FeedHealth(unittest.TestCase):
    def test_healthy_streaming_feed_is_current(self):              # the app sets "STREAMING" (qtn/app.py), not "LIVE"
        r = row(desk('STREAMING'))
        self.assertFalse(r['stale'], r.get('stale_reason'))
        self.assertIsNone(r['stale_reason'])

    def test_live_fixture_replay_are_current(self):
        for f in ('LIVE', 'FIXTURE', 'REPLAY'):
            self.assertFalse(row(desk(f))['stale'], f)

    def test_unhealthy_feed_states_are_stale_not_any_string(self):
        for f in ('STARTING', 'CONNECTING', 'AUTH REQUIRED', 'FEED ERROR', 'DATA STALE', 'SOMETHING NEW', None):
            r = row(desk(f))
            self.assertTrue(r['stale'], f)
            self.assertIn('feed', r['stale_reason'])

    def test_disconnected_quotes_stale_even_while_streaming(self):
        old = {'k': {'recv': AS_OF - timedelta(minutes=10)}}
        r = row(desk('STREAMING', quotes=old, cfg=SimpleNamespace(stale_after_s=90)))
        self.assertTrue(r['stale']);self.assertIn('no quote', r['stale_reason'])
        fresh = {'k': {'recv': AS_OF - timedelta(seconds=5)}}
        self.assertFalse(row(desk('STREAMING', quotes=fresh, cfg=SimpleNamespace(stale_after_s=90)))['stale'])
        self.assertTrue(row(desk('STREAMING', quotes={}, cfg=SimpleNamespace(stale_after_s=90)))['stale'])

    def test_old_bars_are_stale(self):
        r = row(desk('STREAMING', b=bars(end=AS_OF - timedelta(minutes=20))))
        self.assertTrue(r['stale']);self.assertIn('bar', r['stale_reason'])

    def test_session_rollover_is_stale(self):
        r = row(desk('STREAMING', session=SESSION - timedelta(days=1)))
        self.assertTrue(r['stale']);self.assertIn('session', r['stale_reason'])

    def test_bootstrap_failed_or_holiday_is_stale(self):
        self.assertTrue(row(desk('STREAMING', bootstrap_failed='x'))['stale'])
        self.assertTrue(row(desk('STREAMING', holiday=True))['stale'])

    def test_freshness_helper_contract(self):
        ok, why = feed_freshness(desk('STREAMING'), AS_OF)
        self.assertEqual((ok, why), (True, None))


class R4InstrumentClass(unittest.TestCase):
    def ceiling(self, m):
        return instrument_capacity(m, bars(), daily(), AS_OF, SESSION)

    def test_missing_or_none_class_is_unknown_without_inventing_eq(self):
        no_type = {k: v for k, v in MEMBER.items() if k != 'instrument_type'}
        for m in (no_type, dict(MEMBER, instrument_type=None), dict(MEMBER, instrument_type='')):
            r = self.ceiling(m)
            for h in r['horizons'].values():
                self.assertEqual(h['status'], 'UNKNOWN')
                self.assertNotIn('liquidity_ceiling', h)
            self.assertIsNone(r['lot_size'])
            self.assertNotIn('lot_source', r)
            self.assertIn('class', r['horizons']['intraday']['reason'])

    def test_non_eq_and_invalid_lots_are_unknown(self):
        for m in (dict(MEMBER, instrument_type='BE'), dict(MEMBER, instrument_type='eq'), dict(MEMBER, lot_size=True),
                  dict(MEMBER, lot_size=1.0), dict(MEMBER, lot_size='1'), dict(MEMBER, lot_size=-5), dict(MEMBER, lot_size=0)):
            self.assertEqual(self.ceiling(m)['horizons']['intraday']['status'], 'UNKNOWN', m)

    def test_master_derived_eq_member_still_computes(self):
        from qtn.universe import build_universe
        r = self.ceiling(MEMBER)
        self.assertEqual(r['horizons']['intraday']['liquidity_ceiling'], 1041)
        self.assertEqual(r['lot_source'], 'universe member (Upstox instrument master), EQ')
        # an instrument-master row run through the real universe builder
        cons = b'Company Name,Industry,Symbol,Series,ISIN Code\nUnion Bank of India,Financial Services,UNIONBANK,EQ,INE692A01016\n'
        master = [{'segment': 'NSE_EQ', 'instrument_type': 'EQ', 'trading_symbol': 'UNIONBANK', 'name': 'UNION BANK OF INDIA',
                   'instrument_key': 'NSE_EQ|INE692A01016', 'isin': 'INE692A01016', 'lot_size': 1, 'tick_size': 0.01}]
        m = build_universe(cons, master)['members'][0]
        self.assertEqual(m['instrument_type'], 'EQ')
        self.assertEqual(self.ceiling(m)['horizons']['intraday']['liquidity_ceiling'], 1041)


class ProxyLabel(unittest.TestCase):
    def test_policy_and_export_say_volume_proxy(self):
        self.assertIn('VOLUME PROXY', POLICY['label'])
        self.assertIn('not the 20-session time-of-day profile', POLICY['method'])
        p = snapshot(desk('STREAMING'), ['UNIONBANK'], AS_OF)
        rows, page = eod_table(p, {'UNIONBANK': 2})
        self.assertIn('VOLUME PROXY', rows[0]['basis'])
        self.assertIn('CURRENT', rows[0]['basis']);self.assertIn('not entry-time', rows[0]['basis'])
        self.assertIn('volume proxy', page)
        self.assertIn('not entry-time sizing', page)


if __name__ == '__main__':
    unittest.main()
