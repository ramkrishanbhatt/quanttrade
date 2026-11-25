"""ALERT-READ-COMPLETED (P1 of COVER-ALERT-VETO-V1; Astra rev2 review, 19 Nov 2026): additive collector metadata.

The chartink_alerts snapshot gains capture_metadata.read_completed_utc, a microsecond-precision, timezone-aware UTC
stamp taken AFTER the full alert-page read returns. The legacy captured_at_utc (read START, seconds) is unchanged. The
stamp proves nothing about completeness: partial/failed reads keep their coverage flags. Frozen v20 ignores the key.
Fake pages / clocks and in-memory SQLite only."""
import copy
import json
import sqlite3
import unittest
from datetime import datetime
from unittest import mock

import quanttrade_playwright as qp
from alert_first_strategy import run

RULES = json.load(open('rules.json'))
H = ['ALERT NAME', 'TRIGGERED AT', 'COUNT', 'STOCKS']


class FakeLocator:
    def inner_text(self, timeout=None):
        return 'body'


class FakePage:
    url = 'https://chartink.com/alert_triggers/all'

    def locator(self, sel):
        return FakeLocator()

    def title(self):
        return 'alerts'


class Stamp(unittest.TestCase):
    def _snap(self, read_meta, completion):
        order = []

        def fake_read(page):
            order.append('read')
            return [], dict(read_meta), ''

        def fake_precise():
            order.append('stamp')
            return completion
        with mock.patch.object(qp, 'utc_now', return_value='2026-11-20T04:59:59+00:00'), \
                mock.patch.object(qp, 'day_alert_tables', side_effect=fake_read), \
                mock.patch.object(qp, 'utc_now_precise', side_effect=fake_precise):
            item = qp.snapshot_page(FakePage(), 'chartink_alerts')
        return item, order

    def test_stamp_is_taken_after_the_read_and_start_field_unchanged(self):
        item, order = self._snap({'continuity': True, 'warnings': []}, '2026-11-20T05:00:00.900000+00:00')
        self.assertEqual(order, ['read', 'stamp'])
        self.assertEqual(item['captured_at_utc'], '2026-11-20T04:59:59+00:00')     # legacy start stamp untouched
        self.assertEqual(item['capture_metadata']['read_completed_utc'], '2026-11-20T05:00:00.900000+00:00')
        self.assertEqual(item['capture_metadata']['read_completed_precision'], 'microsecond')

    def test_subsecond_completion_is_not_before_an_earlier_subsecond_decision(self):
        item, _ = self._snap({'continuity': True, 'warnings': []}, '2026-11-20T05:00:00.900000+00:00')
        done = datetime.fromisoformat(item['capture_metadata']['read_completed_utc'])
        self.assertGreater(done, datetime.fromisoformat('2026-11-20T05:00:00.100000+00:00'))  # seconds-only would say <=

    def test_partial_read_keeps_its_coverage_flags(self):
        meta = {'continuity': False, 'pagination_complete': False, 'warnings': ['Alert page read failed: Timeout']}
        item, _ = self._snap(meta, '2026-11-20T05:00:01.000001+00:00')
        m = item['capture_metadata']
        self.assertFalse(m['continuity']); self.assertFalse(m['pagination_complete'])
        self.assertEqual(m['warnings'], meta['warnings'])
        self.assertIn('read_completed_utc', m)                                     # stamped, certifies nothing

    def test_only_alert_snapshots_get_the_key(self):
        with mock.patch.object(qp, 'table_data', return_value=[]), mock.patch.object(qp, 'utc_now_precise') as p:
            item = qp.snapshot_page(FakePage(), 'chartink_dashboard')
        self.assertNotIn('read_completed_utc', item['capture_metadata'])
        p.assert_not_called()

    def test_precise_clock_is_aware_microsecond_utc(self):
        s = qp.utc_now_precise()
        t = datetime.fromisoformat(s)
        self.assertEqual(t.utcoffset().total_seconds(), 0)
        self.assertRegex(s, r'T\d\d:\d\d:\d\d\.\d{6}\+00:00$')

    def test_real_clock_crosses_second_boundary_without_truncation(self):
        ticks = iter([datetime(2026, 11, 20, 4, 59, 59, 999999, tzinfo=qp.timezone.utc),
                      datetime(2026, 11, 20, 5, 0, 0, 1, tzinfo=qp.timezone.utc)])

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return next(ticks)
        with mock.patch.object(qp, 'datetime', Clock):
            a, b = qp.utc_now_precise(), qp.utc_now_precise()
        self.assertEqual((a, b), ('2026-11-20T04:59:59.999999+00:00', '2026-11-20T05:00:00.000001+00:00'))


class V20Unchanged(unittest.TestCase):
    def _run(self, extra_meta):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE browser_snapshots(id INTEGER PRIMARY KEY,source TEXT,captured_at_utc TEXT,tables_json TEXT,'
                   'capture_metadata_json TEXT,links_json TEXT)')
        meta = dict(reader='direct-url-incremental-v2', day_selected=True, verified_date='2026-10-16', continuity=True, **extra_meta)
        rows = [['Alert for ' + f, 'Fri, Oct 16, 2026 10:25 AM', '2', 'GOODCO, OTHERCO']
                for f in ('BREAKOUT DETECTOR', 'EARLY MOMENTUM DISCOVERY', 'VOLUME BLAST DETECTOR')]
        db.execute('INSERT INTO browser_snapshots(source,captured_at_utc,tables_json,capture_metadata_json,links_json) VALUES(?,?,?,?,?)',
                   ('chartink_alerts', '2026-10-16T04:59:30+00:00', json.dumps([dict(headers=H, rows=rows)]), json.dumps(meta), '[]'))
        row = lambda s, **o: dict({'symbol': s, 'ltp': 100, 'vwap': 99.5, '15m vwap': 99.4, '15m supertrend(7,3)': 90, '5m close': 100,
                                   '5m open': 99.5, '1m open': 99.5, '1m buy orders quantity': 60, '1m sell order quantity': 40,
                                   '5m buy/sell qty ratio': 1.5, 'vo 20 sma - v/smar': 3, '5m low': 99.5, '5m high': 100,
                                   'daily volume': 3000000, '15m avg true range': .2, 'prev 15m high': 100, 'daily buy avg qty': 10}, **o)
        calls, diag, digest, watch = run(db, {'BREAKOUT DETECTOR': {'GOODCO': row('GOODCO'), 'OTHERCO': row('OTHERCO', **{'daily volume': 1000})}},
                                         '2026-10-16T05:00:00+00:00', '16th Oct, 10:30am', copy.deepcopy(RULES),
                                         datetime.fromisoformat('2026-10-16T05:00:00+00:00'))
        funnel = db.execute('SELECT side,symbol,classification,groups_json,blockers_json,detail_json FROM admission_funnel ORDER BY rowid').fetchall()
        return calls, diag, watch, funnel

    def test_v20_admissions_funnel_and_quantities_identical(self):
        a = self._run({})
        b = self._run({'read_completed_utc': '2026-10-16T04:59:31.250000+00:00', 'read_completed_precision': 'microsecond'})
        self.assertEqual(a, b)
        self.assertEqual([c['symbol'] for c in a[0]], ['GOODCO'])
        self.assertEqual(a[0][0]['quantity'], 10)


if __name__ == '__main__':
    unittest.main()
