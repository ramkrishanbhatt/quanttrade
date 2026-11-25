"""Astra round 2 (18 Nov), F1: the capacity service must follow the app's effective session/health contract
(Desk.status) at the request time, without calling the mutating status() method. Includes Astra's two expected-fixed
cases verbatim in substance, plus every phase boundary. Synthetic data; no app, network or ledger."""
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

from qtn.liquidity_capacity import feed_freshness, session_phase
from qtn.timeutil import IST
from tests.test_liquidity_capacity import AS_OF, bars
from tests.test_liquidity_capacity_corrections import desk, row

CFG = SimpleNamespace(stale_after_s=90)


def at(h, m, s=0, day=AS_OF):
    return day.replace(hour=h, minute=m, second=s)


def live_desk(now, feed='STREAMING', live_since=AS_OF.replace(hour=9, minute=21), **kw):
    """A healthy desk at `now`: recent quote, completed bar ending at the last 5m boundary, live boundary evaluated."""
    end = now.replace(minute=now.minute - now.minute % 5, second=0)
    kw.setdefault('session', now.date())
    return desk(feed, b=bars(end=end), quotes={'k': {'recv': now - timedelta(seconds=5)}}, cfg=CFG,
                live_since=live_since, **kw)


class AstraRound2Cases(unittest.TestCase):
    def test_after_close_is_last_known_even_with_recent_quote(self):
        now = at(15, 31)
        d = desk('STREAMING', b=bars(end=now.replace(minute=30)), quotes={'k': {'recv': now - timedelta(seconds=5)}},
                 cfg=CFG, live_since=AS_OF)
        self.assertTrue(row(d, now)['stale'], '15:31 must not be CURRENT with the dated 15:30 session close')

    def test_warmup_is_not_current(self):
        d = desk('STREAMING', quotes={'k': {'recv': AS_OF - timedelta(seconds=5)}}, cfg=CFG, live_since=None)
        self.assertTrue(row(d)['stale'], 'no live boundary evaluated: WARMING UP, not CURRENT')


class PhaseBoundaries(unittest.TestCase):
    def phase(self, now, **kw):
        return session_phase(live_desk(now, **kw), now)

    def test_each_phase_matches_desk_status_names(self):
        cases = [(at(8, 59, 59), 'SESSION CLOSED'),            # before open - 15 min
                 (at(9, 0), 'PRE-OPEN'), (at(9, 14, 59), 'PRE-OPEN'),
                 (at(9, 15), 'WAITING FOR FIRST BUCKET'), (at(9, 20, 2), 'WAITING FOR FIRST BUCKET'),
                 (at(9, 20, 3), 'LIVE'), (at(10, 30), 'LIVE'),
                 (at(15, 30), 'LIVE'),                          # dated close boundary itself (Desk: now > close)
                 (at(15, 30, 1), 'SESSION CLOSED'), (at(15, 31), 'SESSION CLOSED'), (at(20, 0), 'SESSION CLOSED')]
        for now, want in cases:
            self.assertEqual(self.phase(now), want, now.time())

    def test_warmup_between_first_bucket_and_first_live_boundary(self):
        self.assertEqual(self.phase(at(10, 30), live_since=None), 'WARMING UP')

    def test_weekend_is_closed(self):
        sat = datetime(2026, 11, 21, 10, 30, tzinfo=IST)
        self.assertEqual(sat.weekday(), 5)
        self.assertEqual(self.phase(sat), 'SESSION CLOSED')

    def test_holiday_rollover_bootstrap_and_data_stale(self):
        self.assertEqual(self.phase(at(10, 30), holiday=True), 'SESSION CLOSED')
        self.assertEqual(self.phase(at(10, 30), session=AS_OF.date() - timedelta(days=1)), 'SESSION CLOSED')
        self.assertEqual(self.phase(at(10, 30), bootstrap_failed='x'), 'BOOTSTRAP FAILED')
        now = at(10, 30)
        d = live_desk(now)
        d.quotes = {'k': {'recv': now - timedelta(minutes=5)}}
        self.assertEqual(session_phase(d, now), 'DATA STALE')

    def test_only_live_is_current_for_a_streaming_feed(self):
        for now, kw, current in [(at(10, 30), {}, True), (at(9, 5), {}, False), (at(9, 17), {}, False),
                                 (at(10, 30), {'live_since': None}, False), (at(15, 31), {}, False)]:
            r = row(live_desk(now, **kw), now)
            self.assertEqual(r['stale'], not current, (now.time(), kw, r.get('stale_reason')))

    def test_after_close_keeps_last_known_proxy_with_reason(self):
        now = at(15, 31)
        r = row(live_desk(now), now)
        self.assertTrue(r['stale'])
        self.assertIn('SESSION CLOSED', r['stale_reason'])
        self.assertIn('last-known', r['stale_reason'])
        self.assertEqual(r['horizons']['intraday']['liquidity_ceiling'], 1041)   # retained, labelled last-known

    def test_warmup_reason_is_named(self):
        r = row(live_desk(at(10, 30), live_since=None), at(10, 30))
        self.assertIn('WARMING UP', r['stale_reason'])

    def test_fixture_and_replay_are_not_clock_demoted_but_labelled(self):
        for f in ('FIXTURE', 'REPLAY'):
            for now in (at(15, 31), at(10, 30)):
                d = live_desk(now, feed=f, live_since=None)
                self.assertEqual(session_phase(d, now), f)
                p = __import__('qtn.liquidity_capacity', fromlist=['snapshot']).snapshot(d, ['UNIONBANK'], now)
                self.assertFalse(p['rows']['UNIONBANK']['stale'], (f, now.time()))
                self.assertEqual(p['feed_state'], f)

    def test_helper_does_not_mutate_the_desk(self):
        d = live_desk(at(15, 31))
        d.last_error = None
        before = dict(vars(d))
        ok, why = feed_freshness(d, at(15, 31))
        self.assertFalse(ok)
        self.assertEqual(set(vars(d)), set(before))
        self.assertIsNone(d.last_error)


if __name__ == '__main__':
    unittest.main()
