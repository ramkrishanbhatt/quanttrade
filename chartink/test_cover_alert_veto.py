"""COVER-ALERT-VETO-V1 (P2): separately versioned paper candidate, staged only. Spec rev3 (Astra GO to build, 19 Nov).

Admission = v20 on its original evidence AND the added cover check (never looser than v20). Added reasons:
COVER_EXIT_ALERT_FRESH (known cover age <= 900 s), COVER_ALERT_COVERAGE_UNKNOWN (a newer/any cover cannot be excluded),
COVER_REENTRY_NOT_CONFIRMED (expired known cover, newer excluded, no genuinely post-cover short confluence).
Availability = read_completed_utc of the first listing snapshot (P1); first_captured is the read START only.
In-memory / temporary SQLite and fake clocks only. Frozen v20, open positions, longs, prices and quantities unchanged."""
import copy
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import alert_first_strategy as afs
import cover_alert_veto as cav

IST = ZoneInfo('Asia/Kolkata')
HERE = Path(__file__).resolve().parent
LIVE = json.loads((HERE / 'rules.json').read_text())
H = ['ALERT NAME', 'TRIGGERED AT', 'COUNT', 'STOCKS']
COVER = 'SHORT EXIT (COVER EXIT)'
BEAR = ('RISK-OFF / LONG EXIT STATE', 'EXHAUSTION + SELLER DOMINANCE DETECTOR')
BULL2 = ('BREAKOUT DETECTOR', 'EARLY MOMENTUM DISCOVERY')


def variant(**over):
    c = copy.deepcopy(LIVE)
    c['version'] = 'test-cover-alert-veto-v1'
    c['alert_first']['cover_alert_veto'] = dict({'identity': 'COVER-ALERT-VETO-V1', 'enabled': True, 'freshness_seconds': 900,
                                                 'reentry': 'POST_COVER_CONFLUENCE', 'unknown_policy': 'BLOCK',
                                                 'status': 'PROVISIONAL'}, **over)
    return c


def at(hms):
    """'10:29:30.5' IST on 16 Oct 2026 -> aware UTC datetime."""
    h, m, s = (hms.split(':') + ['0'])[:3]
    sec = float(s)
    return datetime(2026, 10, 16, int(h), int(m), int(sec), int(round((sec % 1) * 1e6)), tzinfo=IST).astimezone(timezone.utc)


def trig(hm):
    h, m = map(int, hm.split(':'))
    return 'Fri, Oct 16, 2026 %d:%02d %s' % (h % 12 or 12, m, 'AM' if h < 12 else 'PM')


def short_row(symbol, **over):
    r = {'symbol': symbol, 'ltp': 100, 'vwap': 100.5, '15m vwap': 100.6, '15m supertrend(7,3)': 110, '5m close': 100,
         '5m open': 100.5, '1m open': 100.5, '1m buy orders quantity': 40, '1m sell order quantity': 60,
         '5m buy/sell qty ratio': .6, 'vo 20 sma - v/smar': 3, '5m low': 100, '5m high': 100.5, 'daily volume': 3000000,
         '15m avg true range': .2, 'prev 15m low': 100, 'daily buy avg qty': 10}
    r.update(over)
    return r


class Fixture(unittest.TestCase):
    def setUp(self):
        self.clock_values = None
        p = mock.patch.object(cav, 'CLOCK', side_effect=self._clock)
        p.start()
        self.addCleanup(p.stop)
        self.cutoff = at('10:30:00.5')

    def _clock(self):
        if self.clock_values:
            return self.clock_values.pop(0)
        return self.cutoff

    def db(self, path=None, autocommit=False):
        db = sqlite3.connect(path or ':memory:', isolation_level=None if autocommit else '')
        db.execute('CREATE TABLE IF NOT EXISTS browser_snapshots(id INTEGER PRIMARY KEY,source TEXT,captured_at_utc TEXT,'
                   'tables_json TEXT,capture_metadata_json TEXT,links_json TEXT)')
        if not autocommit:
            db.commit()
        return db

    def snap(self, db, start, rows, completed=10.0, continuity=True, meta_over=None):
        """rows: (family, 'HH:MM' trigger, [symbols], declared or None). completed: seconds after start, or None (pre-P1)."""
        t = at(start)
        meta = dict(reader='live-latest-url-incremental-v3', day_selected=True, verified_date='2026-10-16', continuity=continuity)
        if completed is not None:
            meta.update(read_completed_utc=(t + timedelta(seconds=completed)).isoformat(timespec='microseconds'),
                        read_completed_precision='microsecond')
        meta.update(meta_over or {})
        table = [['Alert for ' + f, trig(hm), '' if d is None else str(d), ', '.join(s)] for f, hm, s, d in
                 [(r + (None,))[:4] if len(r) == 3 else r for r in rows]]
        db.execute('INSERT INTO browser_snapshots(source,captured_at_utc,tables_json,capture_metadata_json,links_json) VALUES(?,?,?,?,?)',
                   ('chartink_alerts', t.isoformat(timespec='seconds'), json.dumps([dict(headers=H, rows=table)]), json.dumps(meta), '[]'))

    def confluence(self, hm='10:25', symbol='SHRT', n=None):
        return [(f, hm, [symbol], n or 1) for f in BEAR]

    def go(self, db, config, widgets=None, observed='10:30', bucket='16th Oct, 10:30am', active=None):
        widgets = widgets if widgets is not None else {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT')}}
        obs = at(observed).isoformat(timespec='seconds')
        out = afs.run(db, widgets, obs, bucket, config, datetime.fromisoformat(obs), active_hashes=active)
        return out

    def funnel(self, db, symbol='SHRT', config=None):
        digest = __import__('hashlib').sha256(json.dumps(config, sort_keys=True).encode()).hexdigest() if config else None
        q = 'SELECT blockers_json,detail_json FROM admission_funnel WHERE symbol=?' + (' AND hash=?' if digest else '') + ' ORDER BY rowid DESC'
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='admission_funnel'").fetchone():
            return None, None                                  # v20 REJECTed before its blocker stage: no funnel row
        r = db.execute(q, (symbol, digest) if digest else (symbol,)).fetchone()
        return (json.loads(r[0]), json.loads(r[1])) if r else (None, None)

    def admitted(self, out, symbol='SHRT'):
        return any(c['symbol'] == symbol and c['side'] == 'short' for c in out[0])

    def case(self, rows_by_snap, config=None, widgets=None, cutoff=None):
        """Run v20 and the variant on identical fresh DBs; return (v20_admitted, v20_blockers, var_admitted, var_blockers, evidence)."""
        res = []
        for cfg in (LIVE, config or variant()):
            db = self.db()
            for start, rows, *kw in rows_by_snap:
                self.snap(db, start, rows, **(kw[0] if kw else {}))
            if cutoff is not None:
                self.cutoff = cutoff
            out = self.go(db, cfg, widgets)
            b, d = self.funnel(db, config=cfg)
            res.append((self.admitted(out), b, d))
        (va, vb, _), (xa, xb, xd) = res
        return va, vb, xa, xb, (xd or {}).get('cover_alert_veto_evidence')


BASE = ('10:29:30', [(f, '10:25', ['SHRT'], 1) for f in BEAR])


class Reproduction(Fixture):
    def test_astra_alert_only_cover_fixture(self):
        """Named diagnostic fixture (Astra round 3): alert-stream-only cover at 10:26, captured 10:29:30."""
        va, vb, xa, xb, ev = self.case([('10:29:30', [(f, '10:25', ['SHRT'], 1) for f in BEAR] + [(COVER, '10:26', ['SHRT'], 1)])])
        self.assertTrue(va)                                    # frozen v20: still admitted (pinned)
        self.assertEqual(vb, [])
        self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_EXIT_ALERT_FRESH'])
        self.assertTrue(ev['presence']['known'])
        self.assertEqual(ev['added_reason'], 'COVER_EXIT_ALERT_FRESH')


class Boundaries(Fixture):
    ROWS = [('10:15:30', [(COVER, '10:15', ['SHRT'], 1)]), BASE]

    def test_exactly_900_seconds_is_fresh(self):
        va, _, xa, xb, ev = self.case(self.ROWS, cutoff=at('10:30:00'))
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_EXIT_ALERT_FRESH'])
        self.assertEqual(ev['run_clock']['age_s'], 900.0)

    def test_one_microsecond_later_is_expired_and_post_cover_reentry_admits(self):
        va, _, xa, xb, ev = self.case(self.ROWS, cutoff=at('10:30:00.000001'))
        self.assertTrue(va); self.assertTrue(xa)               # functional pass: not always blocking
        self.assertEqual(xb, [])
        self.assertEqual(ev['newer_cover_exclusion'], 'NEWER_EXCLUDED_VERIFIED')
        self.assertTrue(ev['post_cover_confluence']['confirmed'])
        self.assertIsNone(ev['added_reason'])


class PresenceAndCoverage(Fixture):
    def test_known_expired_plus_truncated_newer_cover_is_unknown(self):
        """Astra counterexample: known 09:30 cover, truncated 10:00 cover list omitting SHRT, 10:05-type decision."""
        rows = [('09:30:30', [(COVER, '09:30', ['SHRT'], 1)]), ('10:00:30', [(COVER, '10:00', ['OTHER'], 300)]), BASE]
        va, _, xa, xb, ev = self.case(rows)
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertEqual(ev['newer_cover_exclusion'], 'NEWER_POSSIBLE_UNKNOWN')
        self.assertIn('COVER_LIST_TRUNCATED_OR_UNCOUNTED', ev['unknown_reasons'])

    def test_known_expired_plus_verified_later_coverage_admits(self):
        rows = [('09:30:30', [(COVER, '09:30', ['SHRT'], 1)]), ('10:00:30', [(COVER, '10:00', ['OTHER'], 1)]), BASE]
        va, _, xa, xb, ev = self.case(rows)
        self.assertTrue(va); self.assertTrue(xa); self.assertEqual(xb, [])

    def test_known_fresh_plus_unknown_newer_is_fresh(self):
        rows = [('10:20:30', [(COVER, '10:20', ['SHRT'], 1)]), ('10:24:30', [(COVER, '10:24', ['OTHER'], 300)]), BASE]
        _, _, xa, xb, _ = self.case(rows)
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_EXIT_ALERT_FRESH'])

    def test_no_cover_and_truncated_cover_list_is_unknown(self):
        rows = [('10:10:30', [(COVER, '10:10', ['OTHER'], 300)]), BASE]
        va, _, xa, xb, ev = self.case(rows)
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertFalse(ev['presence']['known'])

    def test_no_cover_verified_absence_admits(self):
        rows = [('10:10:30', [(COVER, '10:10', ['OTHER'], 1)]), BASE]
        va, _, xa, xb, ev = self.case(rows)
        self.assertTrue(va); self.assertTrue(xa); self.assertEqual(xb, [])
        self.assertEqual(ev['newer_cover_exclusion'], 'NEWER_EXCLUDED_VERIFIED')

    def test_symbol_present_in_truncated_list_still_vetoes(self):
        rows = [('10:20:30', [(COVER, '10:20', ['SHRT', 'OTHER'], 300)]), BASE]
        _, _, xa, xb, _ = self.case(rows)
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_EXIT_ALERT_FRESH'])

    def test_missing_declared_count_is_unknown(self):
        rows = [('10:10:30', [(COVER, '10:10', ['OTHER'], None)]), BASE]
        _, _, xa, xb, ev = self.case(rows)
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])

    def test_incomplete_session_read_keeps_v20_blocker_and_adds_unknown(self):
        rows = [('10:29:30', BASE[1], {'continuity': False})]
        va, vb, xa, xb, _ = self.case(rows)
        self.assertFalse(va); self.assertIn('ALERT_COVERAGE_UNKNOWN', vb)
        self.assertFalse(xa)
        self.assertEqual(xb[:len(vb)], vb)                     # v20 blockers are a prefix
        self.assertEqual(xb[len(vb):], ['COVER_ALERT_COVERAGE_UNKNOWN'])


class Causality(Fixture):
    def test_read_spanning_the_decision_is_not_known_and_is_unknown(self):
        rows = [BASE, ('10:29:50', [(COVER, '10:26', ['SHRT'], 1)], {'completed': 11.0})]   # completes 10:30:01 > cutoff
        va, _, xa, xb, ev = self.case(rows)
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertFalse(ev['presence']['known'])

    def test_late_backfill_uses_its_own_listing_snapshot(self):
        rows = [('10:29:30', [(f, '10:25', ['SHRT'], 1) for f in BEAR] + [(COVER, '10:05', ['SHRT'], 1)])]
        _, _, xa, xb, ev = self.case(rows)
        lk = ev['presence']['latest_known']
        self.assertEqual(lk['available_at'], at('10:29:40').isoformat(timespec='microseconds'))
        self.assertEqual(lk['first_captured'], at('10:29:30').isoformat(timespec='seconds'))
        self.assertTrue(xa); self.assertEqual(xb, [])            # 25 min old, post-cover 10:25 confluence, verified

    def test_visible_snapshot_started_after_cutoff_is_invalid_time(self):
        """A visible source snapshot whose start is later than the decision cutoff is clock-inconsistent: never known."""
        db = self.db()
        self.snap(db, '10:29:30', BASE[1])
        self.snap(db, '10:30:10', [(COVER, '10:30', ['SHRT'], 1)])  # after observed (v20 ignores it) and after the cutoff
        cfg = variant()
        out = self.go(db, cfg)
        b, d = self.funnel(db, config=cfg)
        ev = d['cover_alert_veto_evidence']
        self.assertFalse(self.admitted(out))
        self.assertFalse(ev['presence']['known'])
        self.assertEqual(b, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertIn('INVALID_TIME', ev['unknown_reasons'])

    def test_completion_after_displayed_capture_time_is_availability(self):
        rows = [('10:20:30', [(COVER, '10:20', ['SHRT'], 1)], {'completed': 45.25}), BASE]
        _, _, _, _, ev = self.case(rows)
        self.assertEqual(ev['presence']['latest_known']['available_at'], at('10:21:15.25').isoformat(timespec='microseconds'))


class OldRowsAndTimes(Fixture):
    def test_pre_p1_snapshot_makes_whole_session_unknown(self):
        rows = [('09:20:30', [('TOP GAINER DETECTOR', '09:20', ['X'], 1)], {'completed': None}), BASE]
        va, _, xa, xb, ev = self.case(rows)
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertFalse(ev['session_instrumented'])
        self.assertIn('SESSION_NOT_FULLY_INSTRUMENTED', ev['unknown_reasons'])

    def test_multiple_covers_latest_restarts_window_and_replay_keeps_first_listing(self):
        rows = [('09:30:30', [(COVER, '09:30', ['SHRT'], 1)]), ('10:20:30', [(COVER, '10:20', ['SHRT'], 1)]),
                ('10:29:30', BASE[1] + [(COVER, '10:20', ['SHRT'], 1)])]
        _, _, xa, xb, ev = self.case(rows)
        self.assertEqual(xb, ['COVER_EXIT_ALERT_FRESH'])
        lk = ev['presence']['latest_known']
        self.assertEqual(lk['triggered'], at('10:20').isoformat())
        self.assertEqual(lk['available_at'], at('10:20:40').isoformat(timespec='microseconds'))   # first listing wins

    def test_naive_completion_time_is_unknown_and_never_raises(self):
        db = self.db()
        self.snap(db, '10:29:30', BASE[1], meta_over={'read_completed_utc': '2026-10-16T04:59:40.000000'})
        cfg = variant()
        out = self.go(db, cfg)
        b, d = self.funnel(db, config=cfg)
        self.assertFalse(self.admitted(out))
        self.assertEqual(b, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertIn('SESSION_NOT_FULLY_INSTRUMENTED', d['cover_alert_veto_evidence']['unknown_reasons'])

    def test_internal_error_blocks_as_unknown(self):
        db = self.db()
        self.snap(db, '10:29:30', BASE[1])
        cfg = variant()
        with mock.patch.object(cav, 'cover_status', side_effect=RuntimeError('boom')):
            out = self.go(db, cfg)
        b, d = self.funnel(db, config=cfg)
        self.assertFalse(self.admitted(out))
        self.assertEqual(b, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertIn('CHECK_ERROR', d['cover_alert_veto_evidence']['unknown_reasons'])


class ReentryEvidence(Fixture):
    def _confirmed(self, cover_hm, events):
        ev = [dict(family=f, observed_at=at(hm).isoformat(), first_captured=at('10:29:30').isoformat(timespec='seconds'),
                   snapshot_id=1, available=at('10:29:40')) for f, hm in events]
        return cav.post_cover_confluence(ev, at(cover_hm), at('10:30:00.5'), variant())['confirmed']

    def test_pre_cover_signals_in_later_ending_bucket_do_not_count(self):
        self.assertFalse(self._confirmed('10:28', [(BEAR[0], '10:26'), (BEAR[1], '10:26')]))

    def test_genuine_post_cover_signals_count(self):
        self.assertTrue(self._confirmed('10:27', [(BEAR[0], '10:29'), (BEAR[1], '10:29')]))

    def test_mixed_insufficient_post_cover_signals_do_not_count(self):
        self.assertFalse(self._confirmed('10:27', [(BEAR[0], '10:26'), (BEAR[1], '10:29')]))

    def test_same_minute_signal_does_not_count(self):
        self.assertFalse(self._confirmed('10:28', [(BEAR[0], '10:28'), (BEAR[1], '10:29')]))

    def test_post_cover_conflict_does_not_confirm(self):
        self.assertFalse(self._confirmed('10:27', [(BEAR[0], '10:29'), (BEAR[1], '10:29'), (BULL2[0], '10:29'), (BULL2[1], '10:29')]))

    def test_expired_cover_with_only_pre_cover_signals_blocks_reentry(self):
        cfg = variant(freshness_seconds=60)                    # test-only window to separate expiry from v20's 15-min age gate
        # bearish pair 10:24 (bucket 10:25), cover 10:26 (bucket 10:30, so frozen v20's bucket veto does not see it)
        rows = [('10:29:30', [(f, '10:24', ['SHRT'], 1) for f in BEAR] + [(COVER, '10:26', ['SHRT'], 1)])]
        va, _, xa, xb, ev = self.case(rows, config=cfg)
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_REENTRY_NOT_CONFIRMED'])
        self.assertFalse(ev['post_cover_confluence']['confirmed'])


class AdditiveInvariant(Fixture):
    def test_v20_blocker_is_prefix_with_added_reason(self):
        w = {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT', **{'daily volume': 1000})}}
        va, vb, xa, xb, _ = self.case([('10:29:30', BASE[1] + [(COVER, '10:26', ['SHRT'], 1)])], widgets=w)
        self.assertFalse(va); self.assertIn('LIQUIDITY_INSUFFICIENT', vb)
        self.assertEqual(xb, vb + ['COVER_EXIT_ALERT_FRESH'])

    def test_mixed_bucket_v20_conflict_is_never_lifted_by_filtering(self):
        # pre-cover bullish pair conflicts v20's bucket; the post-cover-only set would be conflict-free
        rows = [('10:29:30', [(f, '10:26', ['SHRT'], 1) for f in BULL2] + [(COVER, '10:26', ['SHRT'], 1)] +
                 [(f, '10:27', ['SHRT'], 1) for f in BEAR])]
        va, vb, xa, xb, ev = self.case(rows, config=variant(freshness_seconds=60))
        self.assertFalse(va)
        self.assertFalse(xa)
        # v20 REJECTs on its own conflicting bucket before the blocker stage; the variant takes the identical path
        self.assertEqual((vb, xb, ev), (None, None, None))

    def test_filtered_reentry_bucket_never_replaces_v20_bucket_or_blockers(self):
        # v20's latest bucket (10:30) mixes pre-cover bearish 10:26, the cover 10:27 and post-cover bearish 10:29:
        # v20 blocks COVER_EXIT_ACTIVE. The post-cover-only set is a valid conflict-free confluence, which satisfies the
        # variant's re-entry condition but must not lift, replace or reorder v20's blocker or assessment.
        rows = [('10:29:30', [(f, '10:26', ['SHRT'], 1) for f in BEAR] + [(COVER, '10:27', ['SHRT'], 1)] +
                 [(f, '10:29', ['SHRT'], 1) for f in BEAR])]
        cfg = variant(freshness_seconds=60)
        va, vb, xa, xb, ev = self.case(rows, config=cfg)
        self.assertFalse(va); self.assertIn('COVER_EXIT_ACTIVE', vb)
        self.assertFalse(xa)
        self.assertEqual(xb, vb)                               # no added reason, nothing removed
        self.assertTrue(ev['post_cover_confluence']['confirmed'])
        self.assertEqual([e['triggered'] for e in ev['post_cover_confluence']['events']], [at('10:29').isoformat()] * 2)
        self.assertIn('CONFLUENCE_BUCKET', ev['v20_sources'])
        groups = []
        for c in (LIVE, cfg):
            db = self.db(); self.snap(db, *rows[0]); self.go(db, c)
            groups.append(db.execute('SELECT classification,groups_json FROM admission_funnel').fetchone())
        self.assertEqual(groups[0], groups[1])                 # v20's own bucket/assessment kept

    def test_property_v20_blocked_subset_of_variant_blocked(self):
        grid = []
        for cover in (None, '10:26', '10:05'):
            for vol in (3000000, 1000):
                for bull in (False, True):
                    rows = [(f, '10:25', ['SHRT'], 1) for f in BEAR]
                    if bull:
                        rows += [(f, '10:25', ['SHRT'], 1) for f in BULL2]
                    if cover:
                        rows.append((COVER, cover, ['SHRT'], 1))
                    w = {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT', **{'daily volume': vol})}}
                    grid.append(self.case([('10:29:30', rows)], widgets=w))
        for va, vb, xa, xb, _ in grid:
            if not va:
                self.assertFalse(xa)
            if vb is not None:
                self.assertEqual(xb[:len(vb)], vb)
            if xa:
                self.assertTrue(va)
        self.assertTrue(any(xa for _, _, xa, _, _ in grid))     # not an always-block implementation


class Visibility(Fixture):
    def test_separate_writer_cannot_commit_between_snapshot_and_evaluation(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'ev.sqlite3')
        db = self.db(path)
        db.execute('PRAGMA journal_mode=WAL')
        self.snap(db, '10:29:30', BASE[1])
        db.commit()
        seen = {}
        real = cav.establish

        def establish(conn, observed, config):
            ctx = real(conn, observed, config)
            other = sqlite3.connect(path, timeout=0.05)
            try:
                other.execute("INSERT INTO browser_snapshots(source,captured_at_utc,tables_json,capture_metadata_json,links_json) "
                              "VALUES('chartink_alerts','2026-10-16T04:59:45+00:00','[]','{}','[]')")
                other.commit()
                seen['other'] = 'COMMITTED'
            except sqlite3.OperationalError as e:
                seen['other'] = str(e)
            finally:
                other.close()
            return ctx
        cfg = variant()
        with mock.patch.object(cav, 'establish', side_effect=establish):
            out = self.go(db, cfg)
        self.assertIn('locked', seen['other'])
        b, dd = self.funnel(db, config=cfg)
        self.assertEqual(dd['cover_alert_veto_evidence']['visibility'], 'WRITE_TRANSACTION')
        self.assertTrue(self.admitted(out))
        db.close()

    def test_autocommit_connection_cannot_prove_visibility(self):
        db = self.db(autocommit=True)
        self.snap(db, '10:29:30', BASE[1])
        cfg = variant()
        out = self.go(db, cfg)
        b, d = self.funnel(db, config=cfg)
        self.assertFalse(self.admitted(out))
        self.assertEqual(b, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertIn('VISIBILITY_NOT_ESTABLISHED', d['cover_alert_veto_evidence']['unknown_reasons'])

    def test_cutoff_fixed_for_the_run_while_evaluated_at_advances(self):
        db = self.db()
        self.snap(db, '10:29:30', [(f, '10:25', ['SHRT', 'SHRT2'], 2) for f in BEAR])
        self.clock_values = [at('10:30:00.5'), at('10:30:01'), at('10:30:02')]
        cfg = variant()
        self.go(db, cfg, widgets={'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT'), 'SHRT2': short_row('SHRT2')}})
        e1 = self.funnel(db, 'SHRT', cfg)[1]['cover_alert_veto_evidence']
        e2 = self.funnel(db, 'SHRT2', cfg)[1]['cover_alert_veto_evidence']
        self.assertEqual(e1['decision_cutoff_utc'], e2['decision_cutoff_utc'])
        self.assertEqual(e1['decision_cutoff_utc'], at('10:30:00.5').isoformat(timespec='microseconds'))
        self.assertNotEqual(e1['run_clock']['evaluated_at_utc'], e2['run_clock']['evaluated_at_utc'])


class ScopeAndDefault(Fixture):
    def test_key_absent_never_calls_the_variant(self):
        db = self.db()
        self.snap(db, '10:29:30', BASE[1] + [(COVER, '10:26', ['SHRT'], 1)])
        with mock.patch.object(cav, 'establish') as e, mock.patch.object(cav, 'check') as c:
            out = self.go(db, LIVE)
        e.assert_not_called(); c.assert_not_called()
        self.assertTrue(self.admitted(out))
        self.assertNotIn('cover_alert_veto_evidence', self.funnel(db, config=LIVE)[1])

    def test_disabled_key_behaves_as_v20(self):
        va, vb, xa, xb, ev = self.case([('10:29:30', BASE[1] + [(COVER, '10:26', ['SHRT'], 1)])], config=variant(enabled=False))
        self.assertEqual((va, vb), (xa, xb))
        self.assertIsNone(ev)

    def test_provenance_dashboard_and_bucket_sources(self):
        w = {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT')}, COVER: {'SHRT': short_row('SHRT')}}
        _, vb, _, xb, ev = self.case([('10:29:30', BASE[1] + [(COVER, '10:26', ['SHRT'], 1)])], widgets=w)
        self.assertIn('COVER_EXIT_ACTIVE', vb)
        self.assertEqual(xb, vb + ['COVER_EXIT_ALERT_FRESH'])
        self.assertIn('DASHBOARD_WIDGET', ev['v20_sources'])
        self.assertEqual(ev['v20_blockers'], vb)

    def test_longs_unaffected(self):
        rows = [('10:29:30', [(f, '10:25', ['LNG'], 1) for f in ('BREAKOUT DETECTOR', 'EARLY MOMENTUM DISCOVERY', 'VOLUME BLAST DETECTOR')])]
        lrow = {'symbol': 'LNG', 'ltp': 100, 'vwap': 99.5, '15m vwap': 99.4, '15m supertrend(7,3)': 90, '5m close': 100, '5m open': 99.5,
                '1m open': 99.5, '1m buy orders quantity': 60, '1m sell order quantity': 40, '5m buy/sell qty ratio': 1.5,
                'vo 20 sma - v/smar': 3, '5m low': 99.5, '5m high': 100, 'daily volume': 3000000, '15m avg true range': .2,
                'prev 15m high': 100, 'daily buy avg qty': 10}
        res = []
        for cfg in (LIVE, variant()):
            db = self.db()
            self.snap(db, *rows[0])
            out = self.go(db, cfg, widgets={'BREAKOUT DETECTOR': {'LNG': lrow}})
            res.append(([(c['symbol'], c['entry_ltp'], c['quantity'], c['initial_stop']) for c in out[0]], self.funnel(db, 'LNG', cfg)))
        self.assertEqual(res[0][0], res[1][0])
        self.assertEqual(res[0][0][0][0], 'LNG')
        self.assertNotIn('cover_alert_veto_evidence', res[1][1][1])

    def test_parallel_run_and_open_short_exit_unchanged(self):
        """Engine order: v20 then the variant in one connection; an open short exits identically in both ledgers."""
        db = self.db()
        cfg = variant()
        digest = lambda c: __import__('hashlib').sha256(json.dumps(c, sort_keys=True).encode()).hexdigest()
        active = {digest(LIVE), digest(cfg)}
        self.snap(db, '10:29:30', BASE[1])
        self.cutoff = at('10:30:00.5')
        for c in (LIVE, cfg):
            self.go(db, c, active=active)
        self.assertEqual({r[0] for r in db.execute("SELECT hash FROM architecture_calls WHERE symbol='SHRT'")}, active)
        self.snap(db, '10:39:30', [(COVER, '10:36', ['SHRT'], 1)])
        self.cutoff = at('10:40:00.5')
        w = {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT', ltp=99)}}
        for c in (LIVE, cfg):
            self.go(db, c, widgets=w, observed='10:40', bucket='16th Oct, 10:40am', active=active)
        strip = lambda p: {k: v for k, v in json.loads(p).items() if k not in ('config_hash', 'rules_version')}
        a, b = (strip(db.execute("SELECT payload FROM architecture_calls WHERE symbol='SHRT' AND hash=?", (digest(c),)).fetchone()[0])
                for c in (LIVE, cfg))
        self.assertTrue(a['return_frozen'])
        self.assertEqual(a, b)


class StagedConfig(unittest.TestCase):
    def test_staged_file_is_v20_plus_only_the_block(self):
        staged = json.loads((HERE / 'rules_staging' / 'rules_shadow_cover_alert_veto_v1.json').read_text())
        block = staged['alert_first'].pop('cover_alert_veto')
        self.assertEqual(block, {'identity': 'COVER-ALERT-VETO-V1', 'enabled': True, 'freshness_seconds': 900,
                                 'reentry': 'POST_COVER_CONFLUENCE', 'unknown_policy': 'BLOCK', 'status': 'PROVISIONAL'})
        for k in ('version', 'shadow', 'purpose'):
            staged.pop(k, None)
        live = copy.deepcopy(LIVE)
        live.pop('version'); live.pop('shadow', None); live.pop('purpose', None)
        self.assertEqual(staged, live)

    def test_not_active(self):
        self.assertFalse((HERE / 'rules_active_shadows' / 'rules_shadow_cover_alert_veto_v1.json').exists())



# --- Astra's 45b9843 review regressions, copied UNCHANGED from
# quanttrade_next/docs/research/2026-11-18/personal_eod_review/implementation_review_45b9843/review_regressions.py
import sys as _sys
f = _sys.modules[__name__]


class CutoffRegressions(f.Fixture):
    def evaluate(self, db, cutoff):
        self.cutoff = f.at(cutoff)
        cfg = f.variant()
        db.commit()  # all fixture snapshots really predate the engine's later write lock/cutoff
        out = f.afs.run(db, {'RISK-OFF / LONG EXIT STATE': {'SHRT': f.short_row('SHRT')}},
                       f.at('10:30:00').isoformat(timespec='seconds'), '16th Oct, 10:30am', cfg,
                       self.cutoff)  # baseline freshness is also evaluated against the actual wall clock
        blockers, detail = self.funnel(db, config=cfg)
        return out, blockers, detail['cover_alert_veto_evidence']

    def test_committed_cover_after_dashboard_stamp_before_cutoff_is_used(self):
        db = self.db()
        self.snap(db, '10:29:30', f.BASE[1])
        self.snap(db, '10:30:05', [(f.COVER, '10:30', ['SHRT'], 1)], completed=10)
        out, blockers, ev = self.evaluate(db, '10:30:30')
        print('VISIBLE_COVER_CASE', 'admitted', self.admitted(out), 'blockers', blockers,
              'presence', ev['presence'], 'exclusion', ev['newer_cover_exclusion'])
        self.assertIn(f.cav.FRESH, blockers)
        self.assertFalse(self.admitted(out))

    def test_alert_read_freshness_is_checked_at_actual_cutoff(self):
        db = self.db()
        self.snap(db, '10:29:30', f.BASE[1])
        # Dashboard age 179 s is within v20's 180-s limit, but the alert read is 209 s old.
        out, blockers, ev = self.evaluate(db, '10:32:59')
        print('STALE_READ_CASE', 'admitted', self.admitted(out), 'blockers', blockers,
              'cutoff', ev['decision_cutoff_utc'], 'exclusion', ev['newer_cover_exclusion'])
        self.assertIn(f.cav.UNKNOWN, blockers)
        self.assertFalse(self.admitted(out))


class SourceAsOf(Fixture):
    """R1/R2 equivalents: the variant reads committed source rows up to its cutoff, not the dashboard stamp."""

    def at_cutoff(self, snaps, cutoff, config=None, widgets=None):
        res = []
        for cfg in (LIVE, config or variant()):
            db = self.db()
            for start, rows, *kw in snaps:
                self.snap(db, start, rows, **(kw[0] if kw else {}))
            db.commit()
            self.cutoff = at(cutoff)
            out = afs.run(db, widgets or {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT')}},
                          at('10:30:00').isoformat(timespec='seconds'), '16th Oct, 10:30am', cfg, self.cutoff)
            b, d = self.funnel(db, config=cfg)
            res.append((self.admitted(out), b, (d or {}).get('cover_alert_veto_evidence')))
        return res

    def test_post_observed_cover_links_its_snapshot_and_records_lags(self):
        (va, vb, _), (xa, xb, ev) = self.at_cutoff([BASE, ('10:30:05', [(COVER, '10:30', ['SHRT'], 1)])], '10:30:30')
        self.assertTrue(va); self.assertEqual(vb, [])          # frozen v20 baseline unchanged (cut at observed)
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_EXIT_ALERT_FRESH'])
        lk = ev['presence']['latest_known']
        self.assertEqual((lk['snapshot_id'], lk['available_at']), (2, at('10:30:15').isoformat(timespec='microseconds')))
        sr = ev['run_clock']['source_read']
        self.assertEqual((sr['snapshot_id'], sr['lag_start_s'], sr['lag_completion_s']), (2, 25.0, 15.0))
        self.assertEqual(ev['source_as_of'], 'DECISION_CUTOFF')

    def test_post_observed_truncated_cover_list_is_unknown(self):
        (va, _, _), (xa, xb, ev) = self.at_cutoff([BASE, ('10:30:05', [(COVER, '10:30', ['OTHER'], 300)])], '10:30:30')
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertIn('COVER_LIST_TRUNCATED_OR_UNCOUNTED', ev['unknown_reasons'])

    def test_post_observed_complete_cover_list_without_symbol_is_verified(self):
        (va, _, _), (xa, xb, ev) = self.at_cutoff([BASE, ('10:30:05', [(COVER, '10:30', ['OTHER'], 1)])], '10:30:30')
        self.assertTrue(va); self.assertTrue(xa); self.assertEqual(xb, [])
        self.assertEqual(ev['newer_cover_exclusion'], 'NEWER_EXCLUDED_VERIFIED')

    def test_post_observed_snapshot_completing_after_cutoff_is_unknown(self):
        snaps = [BASE, ('10:30:05', [(COVER, '10:30', ['SHRT'], 1)], {'completed': 40.0})]   # completes 10:30:45
        (va, _, _), (xa, xb, ev) = self.at_cutoff(snaps, '10:30:30')
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertFalse(ev['presence']['known'])
        self.assertIn('SNAPSHOT_COMPLETES_AFTER_CUTOFF', ev['unknown_reasons'])

    def test_post_observed_unreadable_payload_is_unknown(self):
        res = []
        for cfg in (LIVE, variant()):
            db = self.db()
            self.snap(db, *BASE)
            self.snap(db, '10:30:05', [])
            db.execute("UPDATE browser_snapshots SET tables_json='{not json' WHERE id=2")
            db.commit()
            self.cutoff = at('10:30:30')
            out = afs.run(db, {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT')}}, at('10:30:00').isoformat(timespec='seconds'),
                          '16th Oct, 10:30am', cfg, self.cutoff)
            res.append((self.admitted(out), self.funnel(db, config=cfg)))
        self.assertTrue(res[0][0])                                # v20 never reads the post-observed snapshot
        self.assertFalse(res[1][0])
        self.assertEqual(res[1][1][0], ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertIn('SOURCE_PAYLOAD_ERROR', res[1][1][1]['cover_alert_veto_evidence']['unknown_reasons'])

    def test_post_observed_bearish_signals_prove_reentry(self):
        # cover 10:26 expired under a test-only 60 s window; the only post-cover bearish pair (10:30) arrives after observed
        snaps = [('10:29:30', [(f, '10:24', ['SHRT'], 1) for f in BEAR] + [(COVER, '10:26', ['SHRT'], 1)]),
                 ('10:30:05', [(f, '10:30', ['SHRT'], 1) for f in BEAR])]
        (va, _, _), (xa, xb, ev) = self.at_cutoff(snaps, '10:30:30', config=variant(freshness_seconds=60))
        self.assertTrue(va); self.assertTrue(xa); self.assertEqual(xb, [])
        post = ev['post_cover_confluence']
        self.assertTrue(post['confirmed'])
        self.assertEqual({e['snapshot_id'] for e in post['events']}, {2})

    def test_stale_source_at_cutoff_records_reason_and_lags(self):
        (va, _, _), (xa, xb, ev) = self.at_cutoff([BASE], '10:32:59')
        self.assertTrue(va); self.assertFalse(xa)
        self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertIn('SOURCE_READ_STALE_AT_CUTOFF', ev['unknown_reasons'])
        self.assertEqual(ev['run_clock']['source_read']['lag_start_s'], 209.0)

    def test_as_of_adapter_matches_frozen_ingestion_up_to_observed(self):
        """Parity: on snapshots through `observed`, the variant's own adapter yields exactly the (symbol, family,
        trigger, first-listing start) set frozen v20 ingests into captured_alert_baseline."""
        fixtures = [[BASE, ('10:29:40', BASE[1] + [(COVER, '10:26', ['SHRT', 'OTHER'], 5)])],
                    [('09:30:30', [(COVER, '09:30', ['SHRT'], 1)]), ('10:00:30', [(COVER, '10:00', ['OTHER'], 300)]), BASE],
                    [('10:29:30', [(f, '10:26', ['SHRT'], 1) for f in BULL2] + [(f, '10:27', ['SHRT', 'X2'], 2) for f in BEAR])]]
        for snaps in fixtures:
            db = self.db()
            for start, rows, *kw in snaps:
                self.snap(db, start, rows, **(kw[0] if kw else {}))
            self.go(db, LIVE)
            frozen = {(s, fam, t, fc) for s, fam, t, fc in db.execute('SELECT symbol,family,triggered,first_captured FROM captured_alert_baseline')}
            db.execute('INSERT INTO architecture_configs VALUES(?,?)', ('x', '{}'))   # open a write transaction like run()
            ctx = cav.establish(db, at('10:30:00').isoformat(timespec='seconds'), variant())
            symbols = {s for s, *_ in frozen} | {'SHRT', 'OTHER', 'X2'}
            mine = {(s, e['family'], e['observed_at'], e['first_captured']) for s in symbols for e in ctx.symbol_events(s)}
            self.assertEqual(mine, frozen)
            db.rollback()



# --- Astra's 7d8fb78 review parser regressions, copied UNCHANGED from
# quanttrade_next/docs/research/2026-11-18/personal_eod_review/implementation_review_7d8fb78/review_regressions.py
class ParserRegressions(f.Fixture):
    def evaluate(self, db):
        self.cutoff = f.at('10:30:30')
        cfg = f.variant()
        db.commit()
        out = f.afs.run(db, {'RISK-OFF / LONG EXIT STATE': {'SHRT': f.short_row('SHRT')}},
                       f.at('10:30').isoformat(timespec='seconds'), '16th Oct, 10:30am', cfg, self.cutoff)
        blockers, detail = self.funnel(db, config=cfg)
        ev = detail['cover_alert_veto_evidence']
        print(self._testMethodName, 'admitted', self.admitted(out), 'blockers', blockers,
              'presence', ev['presence'], 'exclusion', ev['newer_cover_exclusion'])
        return out, blockers

    def test_cover_triggered_during_completed_read_is_known(self):
        db = self.db()
        self.snap(db, '10:29:30', f.BASE[1])
        # Read starts before the minute's cover signal, but returns that signal and completes before the cutoff.
        self.snap(db, '10:29:55', [(f.COVER, '10:30', ['SHRT'], 1)], completed=10)
        out, blockers = self.evaluate(db)
        self.assertIn(f.cav.FRESH, blockers)
        self.assertFalse(self.admitted(out))

    def test_future_cover_row_is_unknown_not_verified_absence(self):
        db = self.db()
        self.snap(db, '10:29:30', f.BASE[1])
        self.snap(db, '10:29:55', [(f.COVER, '10:31', ['SHRT'], 1)], completed=10)
        out, blockers = self.evaluate(db)
        self.assertIn(f.cav.UNKNOWN, blockers)
        self.assertFalse(self.admitted(out))

    def test_unparseable_recognized_cover_row_is_unknown(self):
        db = self.db()
        self.snap(db, '10:29:30', f.BASE[1])
        self.snap(db, '10:29:55', [(f.COVER, '10:28', ['SHRT'], 1)], completed=10)
        sid, raw = db.execute('SELECT id,tables_json FROM browser_snapshots ORDER BY id DESC LIMIT 1').fetchone()
        tables = json.loads(raw)
        tables[0]['rows'][0][1] = 'unparseable trigger'
        # Change the fixture before its first view/commit, not an operational immutable snapshot.
        db.execute('UPDATE browser_snapshots SET tables_json=? WHERE id=?', (json.dumps(tables), sid))
        out, blockers = self.evaluate(db)
        self.assertIn(f.cav.UNKNOWN, blockers)
        self.assertFalse(self.admitted(out))



class ParserOrdering(Fixture):
    """Completion-based timing boundaries and relevance of recognised rows with timing/parse problems."""

    def go_at(self, snaps, cutoff, edit=None):
        res = []
        for cfg in (LIVE, variant()):
            db = self.db()
            for start, rows, *kw in snaps:
                self.snap(db, start, rows, **(kw[0] if kw else {}))
            if edit:
                sid, raw = db.execute('SELECT id,tables_json FROM browser_snapshots ORDER BY id DESC LIMIT 1').fetchone()
                tables = json.loads(raw)
                edit(tables[0]['rows'])
                db.execute('UPDATE browser_snapshots SET tables_json=? WHERE id=?', (json.dumps(tables), sid))
            db.commit()
            self.cutoff = at(cutoff)
            out = afs.run(db, {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT')}}, at('10:30').isoformat(timespec='seconds'),
                          '16th Oct, 10:30am', cfg, self.cutoff)
            b, d = self.funnel(db, config=cfg)
            res.append((self.admitted(out), b, (d or {}).get('cover_alert_veto_evidence')))
        return res

    def test_trigger_equal_to_completion_is_known(self):
        (va, _, _), (xa, xb, ev) = self.go_at([BASE, ('10:29:55', [(COVER, '10:30', ['SHRT'], 1)], {'completed': 5.0})], '10:30:30')
        self.assertTrue(va)                                   # frozen v20 baseline unchanged
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_EXIT_ALERT_FRESH'])
        self.assertEqual(ev['presence']['latest_known']['available_at'], at('10:30:00').isoformat(timespec='microseconds'))

    def test_trigger_equal_to_completion_equal_to_cutoff_is_known_with_zero_age(self):
        (_, _, _), (xa, xb, ev) = self.go_at([BASE, ('10:29:55', [(COVER, '10:30', ['SHRT'], 1)], {'completed': 5.0})], '10:30:00')
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_EXIT_ALERT_FRESH'])
        self.assertEqual(ev['run_clock']['age_s'], 0.0)

    def test_trigger_after_completion_is_contradictory_even_before_cutoff(self):
        (va, _, _), (xa, xb, ev) = self.go_at([BASE, ('10:29:55', [(COVER, '10:31', ['SHRT'], 1)], {'completed': 10.0})], '10:31:30')
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertFalse(ev['presence']['known'])
        self.assertIn('SOURCE_ROW_TIME_INVALID', ev['unknown_reasons'])
        self.assertEqual([(p['snapshot_id'], p['problem'], p['lists_symbol']) for p in ev['source_problems']],
                         [(2, 'TRIGGER_AFTER_COMPLETION', True)])

    def test_bad_time_on_complete_cover_list_without_symbol_does_not_block(self):
        def bad(rows):
            rows[0][1] = 'unparseable trigger'
        (_, _, _), (xa, xb, ev) = self.go_at([BASE, ('10:29:55', [(COVER, '10:28', ['OTHER'], 1)])], '10:30:30', edit=bad)
        self.assertTrue(xa); self.assertEqual(xb, [])
        self.assertEqual(ev['source_problems'], [])

    def test_bad_time_on_truncated_cover_list_is_unknown(self):
        def bad(rows):
            rows[0][1] = 'unparseable trigger'
        (_, _, _), (xa, xb, ev) = self.go_at([BASE, ('10:29:55', [(COVER, '10:28', ['OTHER'], 300)])], '10:30:30', edit=bad)
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertEqual([(p['problem'], p['lists_symbol']) for p in ev['source_problems']], [('UNPARSEABLE_TRIGGER', False)])

    def test_bad_time_on_listed_bearish_row_is_unknown_but_unrelated_family_is_not(self):
        def bad(rows):
            rows[0][1] = 'unparseable trigger'
        (_, _, _), (xa, xb, _) = self.go_at([BASE, ('10:29:55', [(BEAR[0], '10:28', ['SHRT'], 1)])], '10:30:30', edit=bad)
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        (_, _, _), (xa, xb, ev) = self.go_at([BASE, ('10:29:55', [('TOP LOSER DETECTOR', '10:28', ['SHRT'], 1)])], '10:30:30', edit=bad)
        self.assertTrue(xa); self.assertEqual(xb, [])
        self.assertEqual(ev['source_problems'], [])

    def test_future_dated_session_row_is_unknown(self):
        def nextday(rows):
            rows[0][1] = 'Sat, Oct 17, 2026 10:20 AM'
        (_, _, _), (xa, xb, ev) = self.go_at([BASE, ('10:29:55', [(COVER, '10:20', ['SHRT'], 1)])], '10:30:30', edit=nextday)
        self.assertFalse(xa); self.assertEqual(xb, ['COVER_ALERT_COVERAGE_UNKNOWN'])
        self.assertEqual(ev['source_problems'][0]['problem'], 'TRIGGER_DATE_AFTER_SESSION')

    def test_earlier_session_row_is_skipped_as_before(self):
        def prevday(rows):
            rows[0][1] = 'Thu, Oct 15, 2026 10:20 AM'
        (_, _, _), (xa, xb, ev) = self.go_at([BASE, ('10:29:55', [(COVER, '10:20', ['SHRT'], 1)])], '10:30:30', edit=prevday)
        self.assertTrue(xa); self.assertEqual(xb, [])
        self.assertFalse(ev['presence']['known'])

    def test_post_start_bearish_row_counts_for_reentry_once_completed(self):
        # expired cover 10:26 (test-only 60 s window); the bearish pair 10:30 triggers after its read starts (10:29:55)
        snaps = [('10:29:30', [(f, '10:24', ['SHRT'], 1) for f in BEAR] + [(COVER, '10:26', ['SHRT'], 1)]),
                 ('10:29:55', [(f, '10:30', ['SHRT'], 1) for f in BEAR], {'completed': 10.0})]
        res = []
        for cfg in (LIVE, variant(freshness_seconds=60)):
            db = self.db()
            for start, rows, *kw in snaps:
                self.snap(db, start, rows, **(kw[0] if kw else {}))
            db.commit()
            self.cutoff = at('10:30:30')
            out = afs.run(db, {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT')}}, at('10:30').isoformat(timespec='seconds'),
                          '16th Oct, 10:30am', cfg, self.cutoff)
            res.append((self.admitted(out), self.funnel(db, config=cfg)))
        self.assertTrue(res[0][0]); self.assertTrue(res[1][0])
        post = res[1][1][1]['cover_alert_veto_evidence']['post_cover_confluence']
        self.assertTrue(post['confirmed'])
        self.assertEqual({e['snapshot_id'] for e in post['events']}, {2})

class StorageIsolation(Fixture):
    """R3: per-run clock fields are volatile in the shared admission_funnel budget; repeats add no payload bytes."""

    def run_at(self, db, cfg, seconds, vol=1000):
        import evidence_budget  # noqa: F401
        obs = at('10:30:00') + timedelta(seconds=seconds)
        self.cutoff = obs + timedelta(microseconds=500000)
        w = {'RISK-OFF / LONG EXIT STATE': {'SHRT': short_row('SHRT', **{'daily volume': vol})}}
        return afs.run(db, w, obs.isoformat(timespec='seconds'), '16th Oct, 10:30am', cfg, self.cutoff)

    def setup_db(self):
        db = self.db()
        self.snap(db, '10:29:30', BASE[1] + [(COVER, '10:26', ['SHRT'], 1)])
        db.commit()
        return db

    def digest(self, cfg):
        return __import__('hashlib').sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()

    def test_unchanged_variant_decision_repeats_like_v20(self):
        got = []
        for cfg in (LIVE, variant()):
            db = self.setup_db()
            for s in (0, 10, 20):
                self.run_at(db, cfg, s)
            got.append(db.execute("SELECT COUNT(*),SUM(repeat_count) FROM evidence_log_runs WHERE tbl='admission_funnel' AND hash=?",
                                  (self.digest(cfg),)).fetchone())
        self.assertEqual(got[0][0], 1)                         # v20: one decision state for three polls
        self.assertEqual(got[1], got[0])                       # the variant now collapses identically

    def test_first_row_of_a_run_keeps_its_clock_and_source_evidence(self):
        db = self.setup_db()
        cfg = variant()
        self.run_at(db, cfg, 0)
        d = self.funnel(db, config=cfg)[1]['cover_alert_veto_evidence']
        self.assertEqual(d['decision_cutoff_utc'], (at('10:30:00.5')).isoformat(timespec='microseconds'))
        self.assertEqual(d['run_clock']['source_read']['snapshot_id'], 1)

    def test_reason_transition_is_a_new_state(self):
        db = self.setup_db()
        cfg = variant(freshness_seconds=250)                  # cover 10:26: age 240.5 s fresh, then 270.5 s expired
        self.run_at(db, cfg, 0)
        self.run_at(db, cfg, 30)
        b = [json.loads(r[0]) for r in db.execute('SELECT blockers_json FROM admission_funnel WHERE hash=? ORDER BY observed', (self.digest(cfg),))]
        self.assertEqual([x[-1] for x in b], ['COVER_EXIT_ALERT_FRESH', 'COVER_REENTRY_NOT_CONFIRMED'])

    def test_variant_repeats_cannot_starve_baseline_evidence(self):
        import evidence_budget as eb
        real = eb.load_policy
        cfg = variant()
        # measure: bytes after one variant + one v20 state, and the size of v20's next new state
        db = self.setup_db()
        self.run_at(db, cfg, 0); self.run_at(db, LIVE, 0)
        used = db.execute("SELECT bytes FROM evidence_budget_usage WHERE tbl='admission_funnel'").fetchone()[0]
        self.run_at(db, LIVE, 60, vol=3000000)
        need = db.execute("SELECT bytes FROM evidence_budget_usage WHERE tbl='admission_funnel'").fetchone()[0] - used

        def tight(path=None):
            p = real(path)
            p['tables']['admission_funnel']['derived_payload_budget_mb_per_session'] = (used + need + 10) / (1024 * 1024)
            return p
        db = self.setup_db()
        with mock.patch.object(eb, 'load_policy', side_effect=tight):
            self.run_at(db, cfg, 0); self.run_at(db, LIVE, 0)
            for s in range(10, 60, 10):                       # unchanged variant decisions with advancing clocks
                self.run_at(db, cfg, s)
            self.run_at(db, LIVE, 60, vol=3000000)            # a genuinely new baseline state
        logged = db.execute("SELECT payload_logged FROM evidence_log_runs WHERE tbl='admission_funnel' AND hash=? ORDER BY first_observed DESC",
                            (self.digest(LIVE),)).fetchone()[0]
        self.assertEqual(logged, 1)
        self.assertIsNone(db.execute("SELECT 1 FROM evidence_incidents WHERE tbl='admission_funnel' AND kind='BUDGET_REACHED'").fetchone())

    def test_policy_volatile_key_is_targeted(self):
        import evidence_budget as eb
        self.assertEqual(eb.load_policy()['tables']['admission_funnel']['volatile_keys'],
                         ['detail.cover_alert_veto_evidence.decision_cutoff_utc', 'detail.cover_alert_veto_evidence.run_clock'])


if __name__ == '__main__':
    unittest.main()
