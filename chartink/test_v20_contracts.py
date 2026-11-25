"""Current-version (v20 alert_first_v19) contract tests for invariants the legacy v3 suite covered (audit 19 Nov 2026,
Astra-approved): entry cutoff, unlimited admission under the configured null cap, enabled cover-exit veto.
They pin the behaviour of rules.json AS CONFIGURED; a failure is a finding to report, not something to fix by
changing rules. Test-only; in-memory SQLite."""
import copy
import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path

from alert_first_strategy import run

LIVE = json.loads(Path(__file__).with_name("rules.json").read_text())
H = ["ALERT NAME", "TRIGGERED AT", "COUNT", "STOCKS"]
LONG_FAMS = ("BREAKOUT DETECTOR", "EARLY MOMENTUM DISCOVERY", "VOLUME BLAST DETECTOR")


def long_row(symbol, **over):
    r = {'symbol': symbol, 'ltp': 100, 'vwap': 99.5, '15m vwap': 99.4, '15m supertrend(7,3)': 90, '5m close': 100, '5m open': 99.5,
         '1m open': 99.5, '1m buy orders quantity': 60, '1m sell order quantity': 40, '5m buy/sell qty ratio': 1.5,
         'vo 20 sma - v/smar': 3, '5m low': 99.5, '5m high': 100, 'daily volume': 3000000, '15m avg true range': .2,
         'prev 15m high': 100, 'daily buy avg qty': 10}
    r.update(over)
    return r


def short_row(symbol, **over):
    r = {'symbol': symbol, 'ltp': 100, 'vwap': 100.5, '15m vwap': 100.6, '15m supertrend(7,3)': 110, '5m close': 100,
         '5m open': 100.5, '1m open': 100.5, '1m buy orders quantity': 40, '1m sell order quantity': 60,
         '5m buy/sell qty ratio': .6, 'vo 20 sma - v/smar': 3, '5m low': 100, '5m high': 100.5, 'daily volume': 3000000,
         '15m avg true range': .2, 'prev 15m low': 100, 'daily buy avg qty': 10}
    r.update(over)
    return r


class Harness(unittest.TestCase):
    def db(self):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE browser_snapshots(id INTEGER PRIMARY KEY,source TEXT,captured_at_utc TEXT,tables_json TEXT,'
                   'capture_metadata_json TEXT,links_json TEXT)')
        return db

    def alerts(self, db, captured_utc, verified_date, rows):
        meta = dict(reader='direct-url-incremental-v2', day_selected=True, verified_date=verified_date, continuity=True)
        db.execute('INSERT INTO browser_snapshots(source,captured_at_utc,tables_json,capture_metadata_json,links_json) VALUES(?,?,?,?,?)',
                   ('chartink_alerts', captured_utc, json.dumps([dict(headers=H, rows=rows)]), json.dumps(meta), '[]'))

    def run_at(self, db, widgets, observed_utc, bucket_text, config=None):
        return run(db, widgets, observed_utc, bucket_text, config or LIVE, datetime.fromisoformat(observed_utc))

    def blockers(self, db, symbol, observed=None):
        q = 'SELECT blockers_json FROM admission_funnel WHERE symbol=?' + (' AND observed=?' if observed else '') + ' ORDER BY rowid DESC'
        row = db.execute(q, (symbol, observed) if observed else (symbol,)).fetchone()
        return json.loads(row[0]) if row else None


class EntryCutoff(Harness):
    def test_config_is_1400_both_sides(self):
        self.assertEqual((LIVE['long']['last_new_call_ist'], LIVE['short']['last_new_call_ist']), ('14:00', '14:00'))

    def test_cutoff_blocks_new_calls_but_open_calls_keep_being_monitored(self):
        db = self.db()
        self.alerts(db, '2026-10-16T04:59:30+00:00', '2026-10-16',
                    [['Alert for ' + f, 'Fri, Oct 16, 2026 10:25 AM', '1', 'OPENCO'] for f in LONG_FAMS])
        calls, *_ = self.run_at(db, {'BREAKOUT DETECTOR': {'OPENCO': long_row('OPENCO')}}, '2026-10-16T05:00:00+00:00',
                                '16th Oct, 10:30am')
        self.assertEqual([c['symbol'] for c in calls], ['OPENCO'])
        # 14:05 IST: a fresh, otherwise-qualifying confluence for NEWCO; OPENCO trades through its stop
        self.alerts(db, '2026-10-16T08:34:30+00:00', '2026-10-16',
                    [['Alert for ' + f, 'Fri, Oct 16, 2026 2:00 PM', '1', 'NEWCO'] for f in LONG_FAMS])
        obs = '2026-10-16T08:35:00+00:00'
        calls, *_ = self.run_at(db, {'BREAKOUT DETECTOR': {'NEWCO': long_row('NEWCO'),
                                                           'OPENCO': long_row('OPENCO', ltp=90, **{'5m low': 89.5, '5m high': 90.5, '5m open': 90})}},
                                obs, '16th Oct, 2:05pm')
        self.assertNotIn('NEWCO', [c['symbol'] for c in calls])
        self.assertIn('AFTER_LAST_NEW_CALL_TIME', self.blockers(db, 'NEWCO'))
        opened = json.loads(db.execute("SELECT payload FROM architecture_calls WHERE symbol='OPENCO'").fetchone()[0])
        self.assertEqual(opened['last_observed_capture'], obs)               # still monitored after the cutoff
        self.assertTrue(opened['return_frozen'])                             # and exits normally
        self.assertEqual(db.execute("SELECT COUNT(*) FROM architecture_events WHERE symbol='OPENCO' AND kind='EXIT'").fetchone()[0], 1)

    def test_before_cutoff_same_setup_is_admitted(self):
        db = self.db()
        self.alerts(db, '2026-10-16T08:24:30+00:00', '2026-10-16',
                    [['Alert for ' + f, 'Fri, Oct 16, 2026 1:50 PM', '1', 'NEWCO'] for f in LONG_FAMS])
        calls, *_ = self.run_at(db, {'BREAKOUT DETECTOR': {'NEWCO': long_row('NEWCO')}}, '2026-10-16T08:25:00+00:00', '16th Oct, 1:55pm')
        self.assertEqual([c['symbol'] for c in calls], ['NEWCO'])
        self.assertEqual(self.blockers(db, 'NEWCO'), [])


class UnlimitedAdmission(Harness):
    def test_null_daily_cap_admits_every_qualifying_symbol(self):
        self.assertIsNone(LIVE['long']['max_daily_candidates'])
        syms = ['SYM%02d' % i for i in range(8)]                             # more than the legacy caps of 3 / 5
        db = self.db()
        self.alerts(db, '2026-10-16T04:59:30+00:00', '2026-10-16',
                    [['Alert for ' + f, 'Fri, Oct 16, 2026 10:25 AM', '8', ', '.join(syms)] for f in LONG_FAMS])
        calls, *_ = self.run_at(db, {'BREAKOUT DETECTOR': {s: long_row(s) for s in syms}}, '2026-10-16T05:00:00+00:00', '16th Oct, 10:30am')
        self.assertEqual(sorted(c['symbol'] for c in calls), syms)
        self.assertTrue(all(self.blockers(db, s) == [] for s in syms))


class CoverExitVeto(Harness):
    """Finding (reported, not pinned): a COVER EXIT seen ONLY in the alert stream (no dashboard widget row) does not
    veto a new short in the current code. Whether it should is an owner/Astra decision; this suite does not encode it."""
    SHORT_FAMS = ('RISK-OFF / LONG EXIT STATE', 'EXHAUSTION + SELLER DOMINANCE DETECTOR', 'VOLUME BLAST DETECTOR')

    def go(self, cover, config=None):
        db = self.db()
        rows = [['Alert for ' + f, 'Fri, Oct 16, 2026 10:25 AM', '1', 'SHRT'] for f in self.SHORT_FAMS]
        if cover:
            rows.append(['Alert for SHORT EXIT (COVER EXIT)', 'Fri, Oct 16, 2026 10:26 AM', '1', 'SHRT'])
        self.alerts(db, '2026-10-16T04:59:30+00:00', '2026-10-16', rows)
        widgets = {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT')}}
        if cover:   # the veto reads COVER EXIT from the dashboard widget families (the legacy v3 contract, too)
            widgets['SHORT EXIT (COVER EXIT)'] = {'SHRT': short_row('SHRT')}
        out = self.run_at(db, widgets, '2026-10-16T05:00:00+00:00', '16th Oct, 10:30am', config)
        return db, out

    def test_veto_enabled_in_live_config(self):
        self.assertIs(LIVE['alert_first']['cover_exit_veto'], True)

    def test_enabled_veto_blocks_new_short_and_records_blocker(self):
        db, (calls, *_rest) = self.go(cover=True)
        self.assertNotIn('SHRT', [c['symbol'] for c in calls if c.get('side') == 'short'])
        self.assertIn('COVER_EXIT_ACTIVE', self.blockers(db, 'SHRT'))

    def test_without_cover_alert_no_veto_blocker(self):
        db, _ = self.go(cover=False)
        b = self.blockers(db, 'SHRT')
        self.assertIsNotNone(b)
        self.assertNotIn('COVER_EXIT_ACTIVE', b)

    def test_veto_off_records_no_veto_blocker(self):
        off = copy.deepcopy(LIVE)
        off['alert_first']['cover_exit_veto'] = False
        db, _ = self.go(cover=True, config=off)
        self.assertNotIn('COVER_EXIT_ACTIVE', self.blockers(db, 'SHRT'))


if __name__ == '__main__':
    unittest.main()
