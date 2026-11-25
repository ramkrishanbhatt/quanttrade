"""All Chartink alert-first versions use prospective integer PAPER sizes, never retroactive resizing.

Review fix R1/R3 (19 Nov): with a sizing policy, a passing candidate is a reservation; capacity is requested only
after every version's run of the capture; the call starts at a LATER capture at that capture's own price.
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import alert_first_strategy as af
import paper_reservation as PR
import test_v20_contracts as f
from paper_quantity import ID, decision

NOW = datetime.fromisoformat('2026-10-16T05:00:00+00:00')
LATER = NOW + timedelta(minutes=1)
POLICY = {'id': ID, 'enabled': True, 'effective_from': '2026-10-01'}


def size(n, at=None):
    at = at or NOW
    row = {'as_of': at.isoformat(), 'lot_size': 1, 'stale': False, 'horizons': {
        'intraday': {'liquidity_ceiling': n, 'window_minutes': 5, 'status': 'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL'}}}
    return decision(row, 'intraday', at)


def sizer_for(n, decided):
    return lambda syms, t: (lambda s, h, now: size(n, decided))


class ChartinkSizing(unittest.TestCase):
    def setup_case(self):
        h = f.Harness(); db = h.db()
        h.alerts(db, '2026-10-16T04:59:30+00:00', '2026-10-16',
                 [['Alert for ' + fam, 'Fri, Oct 16, 2026 10:25 AM', '1', 'AAA'] for fam in f.LONG_FAMS])
        return h, db, {'BREAKOUT DETECTOR': {'AAA': f.long_row('AAA')}}

    def reserve_and_size(self, n=100_001, decided=None):
        h, db, w = self.setup_case()
        calls, *_ = af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', f.LIVE, NOW, paper_sizer=POLICY)
        self.assertEqual(calls, [])                                # capture k: reservation only, no call
        decided = decided or NOW + timedelta(seconds=5)
        info = PR.size_pending(db, sizer_for(n, decided), clock=lambda: decided)
        return h, db, w, info, decided

    def test_replacement_for_review_R1_entry_not_before_sizing(self):
        """Review R1 assertion through the corrected contract: the call starts at a capture after the decision."""
        h, db, w, info, decided = self.reserve_and_size()
        self.assertEqual(info['sized'], 1)
        w['BREAKOUT DETECTOR']['AAA']['ltp'] = float(w['BREAKOUT DETECTOR']['AAA']['ltp']) + 0.1
        calls, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', f.LIVE, LATER, paper_sizer=POLICY)
        (c,) = calls
        self.assertGreaterEqual(datetime.fromisoformat(c['entry_time']), datetime.fromisoformat(c['paper_quantity']['decision_at']))
        self.assertEqual(c['entry_time'], LATER.isoformat())
        self.assertEqual(c['entry_ltp'], w['BREAKOUT DETECTOR']['AAA']['ltp'])      # this capture's own price
        self.assertNotEqual(c['paper_fill']['decision_reference']['ltp'], c['entry_ltp'])
        self.assertEqual((c['quantity'], c['quantity_source']), (100_001, ID))
        self.assertIs(type(c['quantity']), int)
        self.assertIsNone(c['paper_quantity']['cash_limit'])

    def test_capture_not_after_decision_waits_then_window_expires(self):
        h, db, w, info, decided = self.reserve_and_size(decided=LATER + timedelta(seconds=1))
        calls, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', f.LIVE, LATER, paper_sizer=POLICY)
        self.assertEqual(calls, [])                                # observed before the decision: wait
        late = LATER + timedelta(seconds=PR.CHARTINK_FILL_WINDOW_S + 2)
        calls, *_ = af.run(db, w, late.isoformat(), '16th Oct, 10:34am', f.LIVE, late, paper_sizer=POLICY)
        state = db.execute('SELECT state FROM paper_entry_reservations').fetchall()
        self.assertIn(('EXPIRED',), state)

    def test_unknown_blocks_without_legacy_fallback(self):
        h, db, w = self.setup_case()
        af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', f.LIVE, NOW, paper_sizer=POLICY)
        PR.size_pending(db, lambda s, t: (lambda *a: decision(None, 'intraday', NOW)), clock=lambda: NOW + timedelta(seconds=5))
        calls, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', f.LIVE, LATER, paper_sizer=POLICY)
        self.assertFalse(any(c.get('quantity') == 10 for c in calls))                  # never the captured average
        self.assertEqual(db.execute("SELECT state FROM paper_entry_reservations ORDER BY observed").fetchone()[0], 'UNKNOWN')

    def test_capacity_failure_is_unknown_not_exception(self):
        h, db, w = self.setup_case()
        af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', f.LIVE, NOW, paper_sizer=POLICY)
        def down(*a):
            raise TimeoutError('hung')
        info = PR.size_pending(db, down, clock=lambda: NOW + timedelta(seconds=5))
        self.assertEqual((info['unknown'], info['sized']), (1, 0))
        self.assertIn('capacity_error', info)

    def test_malformed_sizer_output_is_contained(self):
        h, db, w = self.setup_case()
        af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', f.LIVE, NOW, paper_sizer=POLICY)
        info = PR.size_pending(db, lambda s, t: (lambda *a: 'garbage'), clock=lambda: NOW + timedelta(seconds=5))
        self.assertEqual(info['unknown'], 1)

    def test_never_sized_reservation_expires(self):
        h, db, w = self.setup_case()
        af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', f.LIVE, NOW, paper_sizer=POLICY)
        late = NOW + timedelta(seconds=PR.CHARTINK_FILL_WINDOW_S + 60)
        af.run(db, w, late.isoformat(), '16th Oct, 10:34am', f.LIVE, late, paper_sizer=POLICY)
        self.assertIn(('EXPIRED',), db.execute('SELECT state FROM paper_entry_reservations').fetchall())

    def test_stop_on_wrong_side_at_fill_is_refused(self):
        h, db, w, info, decided = self.reserve_and_size()
        stop = json.loads(db.execute('SELECT payload FROM paper_entry_reservations').fetchone()[0])['candidate']['initial_stop']
        w['BREAKOUT DETECTOR']['AAA']['ltp'] = stop - 1
        calls, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', f.LIVE, LATER, paper_sizer=POLICY)
        self.assertFalse([c for c in calls if c.get('quantity_source') == ID])
        self.assertIn(('REFUSED',), db.execute('SELECT state FROM paper_entry_reservations').fetchall())

    def test_existing_call_retains_its_entry_quantity(self):
        h, db, w, info, decided = self.reserve_and_size(1234)
        calls, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', f.LIVE, LATER, paper_sizer=POLICY)
        self.assertEqual(calls[0]['quantity'], 1234)
        later = LATER + timedelta(minutes=1)
        w['BREAKOUT DETECTOR']['AAA']['ltp'] = 90
        PR.size_pending(db, sizer_for(99999, later), clock=lambda: later)
        calls, *_ = af.run(db, w, later.isoformat(), '16th Oct, 10:32am', f.LIVE, later, paper_sizer=POLICY)
        self.assertTrue(calls[0]['return_frozen'])
        self.assertEqual(calls[0]['quantity'], 1234)

    def test_no_sizing_policy_preserves_original_average(self):
        h, db, w = self.setup_case()
        calls, *_ = af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', f.LIVE, NOW)
        self.assertEqual(calls[0]['quantity'], 10)
        self.assertNotIn('paper_quantity', calls[0])
        self.assertFalse(db.execute("SELECT name FROM sqlite_master WHERE name='paper_entry_reservations'").fetchall())

    def test_multiple_versions_sized_in_one_request(self):
        h, db, w = self.setup_case()
        shadow = dict(f.LIVE, version=f.LIVE['version'] + '-shadow-test', shadow=True)
        af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', f.LIVE, NOW, paper_sizer=POLICY)
        af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', shadow, NOW, paper_sizer=POLICY)
        requests = []
        def sizer(syms, t):
            requests.append(sorted(syms))
            return lambda s, hz, now: size(5000, NOW + timedelta(seconds=5))
        info = PR.size_pending(db, sizer, clock=lambda: NOW + timedelta(seconds=5))
        self.assertEqual((requests, info['sized']), ([['AAA']], 2))

    def test_shared_modules_are_identical_to_native(self):
        from paper_quantity import native_root
        here = Path(__file__).parent
        peer = native_root() / 'qtn'
        for name in ('paper_quantity.py', 'mast_core.py', 'mast_sized.py'):
            self.assertEqual((here / name).read_bytes(), (peer / name).read_bytes(), name)


class ReportOrdering(unittest.TestCase):
    def test_capacity_requested_only_after_every_version_ran(self):
        import quanttrade_engine as qe
        order = []
        def fake_run(db, widgets, observed, bucket, config, now=None, active_hashes=None, paper_sizer=None):
            order.append('run:' + ('shadow' if config.get('shadow') else 'main'))
            PR.reserve(db, '2026-10-16', str(config.get('version', 'v')), 'long', 'AAA', observed, {'side': 'long'})
            return [], [], 'digest', []
        class Recorder:
            def __init__(self, *a, **k):
                order.append('capacity-network'); self.elapsed_s = 0; self.batches = []
            def __call__(self, *a):
                return decision(None, 'intraday', NOW)
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(qe, 'DATABASE', Path(tmp) / 'evidence.sqlite3'), \
                patch('alert_first_strategy.run', side_effect=fake_run), \
                patch('paper_quantity.load_policy', return_value=POLICY), \
                patch('paper_quantity.RemoteSizer', Recorder), \
                patch.object(qe, 'RULES', dict(qe.RULES, strategy_engine='alert_first_v19')):
            try:
                qe.architecture_report({}, '16th Oct, 10:30am', NOW.isoformat())
            except Exception:
                pass                                     # later History-tab sections need operational tables
        runs = [i for i, x in enumerate(order) if x.startswith('run:')]
        self.assertIn('capacity-network', order, order)
        self.assertGreater(order.index('capacity-network'), max(runs), order)


class MastOrdering(unittest.TestCase):
    def test_replacement_for_review_R3_exits_before_capacity(self):
        """Review R3 fake book, with the policy active (sizing runs only under an active policy)."""
        import mast_weekly_chartink as mast
        order = []
        book = SimpleNamespace(signals=lambda *a: [{'symbol': 'NEW', 'side': 'long', 'id': 1}],
                               positions=lambda *a: [{'symbol': 'OPEN'}], _intraday=lambda side: False,
                               on_quote=lambda symbol, *a, **k: order.append('exit:' + symbol))
        def capacity(*a, **k):
            order.append('capacity-network')
            return lambda *a: {'quantity': None, 'reason': 'unavailable'}
        quotes = {'quotes': {s: {'status': 'OK'} for s in ('NEW', 'OPEN')}}
        with patch.object(mast, 'urlopen', return_value=BytesIO(json.dumps(quotes).encode())), \
                patch.object(mast, 'captured_quantity', side_effect=AssertionError('no captured average when sized')), \
                patch('paper_quantity.RemoteSizer', side_effect=capacity), \
                patch('paper_quantity.load_policy', return_value=POLICY):
            mast.run_quotes({}, book, NOW, clock=lambda: NOW)
        self.assertLess(order.index('exit:OPEN'), order.index('capacity-network'), order)
        self.assertLess(order.index('exit:NEW'), order.index('capacity-network'), order)

    def test_absent_policy_keeps_legacy_loop(self):
        import mast_weekly_chartink as mast
        calls = []
        book = SimpleNamespace(signals=lambda *a: [{'symbol': 'NEW'}], positions=lambda *a: [],
                               on_quote=lambda *a, **k: calls.append(a))
        quotes = {'quotes': {'NEW': {'status': 'OK'}}}
        with patch.object(mast, 'urlopen', return_value=BytesIO(json.dumps(quotes).encode())), \
                patch.object(mast, 'captured_quantity', return_value=(7, 'x')), \
                patch('paper_quantity.RemoteSizer', side_effect=AssertionError('no capacity without policy')), \
                patch('paper_quantity.load_policy', return_value=None):
            mast.run_quotes({}, book, NOW)
        self.assertEqual(calls[0][3], 7)                 # legacy captured average still used without policy


class ArchitectureReservation(unittest.TestCase):
    """Legacy architecture-mode engine (architecture_strategy.run) uses the same reservation contract."""
    def db(self):
        import sqlite3
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE dashboard_row_history(symbol,scanner_family,captured_at_utc)')
        return db

    def config(self):
        c = json.loads(Path(__file__).with_name('rules_grouped_v5_research.json').read_text())
        c['grouped_scoring'] = None    # alert-baseline tables are not needed for this entry-path test
        return c

    def cand(self):
        return {'discovery_time': '2026-10-14T03:50:00+00:00', 'tier': 'DIAMOND', 'initial_stop': 99.5,
                'target1': 101.0, 'target2': 101.5, 'entry_ltp': 100.0}

    def run_at(self, db, observed, ltp, sizer=POLICY):
        from architecture_strategy import run
        long_only = lambda row, fams, side, *a, **k: (self.cand(), None) if side == 'long' else (None, 'NOT_LONG_TEST')
        with patch('architecture_strategy.evaluate', side_effect=long_only):
            return run(db, {'BREAKOUT DETECTOR': {'TEST': {'ltp': ltp}}}, observed, '14th Oct, 9:25am', self.config(),
                       now=datetime.fromisoformat(observed), paper_sizer=sizer)

    def test_reserve_then_later_capture_fill(self):
        db = self.db()
        t0 = '2026-10-14T03:55:00+00:00'
        calls, diag, _ = self.run_at(db, t0, 100)
        self.assertEqual(calls, [])
        self.assertIn('PAPER_ENTRY_RESERVED', [d['reason'] for d in diag])
        decided = datetime.fromisoformat(t0) + timedelta(seconds=5)
        PR.size_pending(db, sizer_for(4321, decided), clock=lambda: decided)
        t1 = '2026-10-14T03:56:00+00:00'
        calls, _, _ = self.run_at(db, t1, 100.2)
        (c,) = calls
        self.assertEqual((c['entry_time'], c['entry_ltp'], c['quantity']), (t1, 100.2, 4321))
        self.assertAlmostEqual(c['target1'], 101.6)        # 2R kept: stop 99.5, fill 100.2 -> 100.2 + 2 * 0.7
        self.assertEqual(db.execute('SELECT state FROM paper_entry_reservations').fetchone()[0], 'FILLED')
        self.assertEqual(c['paper_fill']['decision_reference']['ltp'], 100.0)

    def test_stop_distance_rechecked_at_fill(self):
        db = self.db()
        t0 = '2026-10-14T03:55:00+00:00'
        self.run_at(db, t0, 100)
        decided = datetime.fromisoformat(t0) + timedelta(seconds=5)
        PR.size_pending(db, sizer_for(4321, decided), clock=lambda: decided)
        calls, _, _ = self.run_at(db, '2026-10-14T03:56:00+00:00', 102)    # 2.45% from stop > 2% limit
        self.assertEqual(calls, [])
        payload = json.loads(db.execute("SELECT payload FROM paper_entry_reservations WHERE state='REFUSED'").fetchone()[0])
        self.assertEqual(payload['reason'], 'STOP_DISTANCE_LIMIT_AT_FILL')

    def test_absent_policy_legacy_immediate_entry(self):
        db = self.db()
        calls, _, _ = self.run_at(db, '2026-10-14T03:55:00+00:00', 100, sizer=None)
        self.assertEqual(len(calls), 1)
        self.assertNotIn('paper_quantity', calls[0])


class Round2Admission(unittest.TestCase):
    """Round-2 fix S1: a sized reservation fills only if THIS capture's full admission would admit a new entry."""
    SHORT_FAMS = f.CoverExitVeto.SHORT_FAMS

    def long_case(self):
        return ChartinkSizing().setup_case()

    def short_case(self):
        h = f.Harness(); db = h.db()
        h.alerts(db, '2026-10-16T04:59:30+00:00', '2026-10-16',
                 [['Alert for ' + fam, 'Fri, Oct 16, 2026 10:25 AM', '1', 'SHRT'] for fam in self.SHORT_FAMS])
        return h, db, {'RISK-OFF / LONG EXIT STATE': {'SHRT': f.short_row('SHRT')}}

    def reserve(self, db, w, cfg, n=1234):
        calls, *_ = af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', cfg, NOW, paper_sizer=POLICY)
        self.assertEqual(calls, [])
        decided = NOW + timedelta(seconds=5)
        info = PR.size_pending(db, sizer_for(n, decided), clock=lambda: decided)
        self.assertEqual(info['sized'], 1)

    def refused(self, db):
        rows = db.execute("SELECT state,payload FROM paper_entry_reservations").fetchall()
        self.assertEqual([r[0] for r in rows], ['REFUSED'])
        return json.loads(rows[0][1])['reason']

    def test_long_reservation_refused_at_last_entry_cutoff(self):
        cfg = json.loads(json.dumps(f.LIVE)); cfg['long']['last_new_call_ist'] = '10:31'
        h, db, w = self.long_case()
        self.reserve(db, w, cfg)
        calls, diag, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', cfg, LATER, paper_sizer=POLICY)
        self.assertEqual(calls, [])
        self.assertIn('AFTER_LAST_NEW_CALL_TIME', self.refused(db))
        self.assertIn('PAPER_RESERVATION_REFUSED_AT_FILL', [d['reason'] for d in diag])
        calls, *_ = af.run(db, w, (LATER + timedelta(minutes=1)).isoformat(), '16th Oct, 10:32am', cfg,
                           LATER + timedelta(minutes=1), paper_sizer=POLICY)
        self.assertEqual(calls, [])                                    # never filled later either

    def test_short_reservation_refused_at_last_entry_cutoff(self):
        cfg = json.loads(json.dumps(f.LIVE)); cfg['short']['last_new_call_ist'] = '10:31'
        h, db, w = self.short_case()
        self.reserve(db, w, cfg)
        calls, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', cfg, LATER, paper_sizer=POLICY)
        self.assertEqual(calls, [])
        self.assertIn('AFTER_LAST_NEW_CALL_TIME', self.refused(db))

    def test_short_reservation_fills_before_cutoff(self):
        h, db, w = self.short_case()
        self.reserve(db, w, f.LIVE)
        calls, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', f.LIVE, LATER, paper_sizer=POLICY)
        (c,) = calls
        self.assertEqual((c['side'], c['quantity'], c['entry_time']), ('short', 1234, LATER.isoformat()))
        self.assertEqual(c['paper_fill']['admission'], 'RE-EVALUATED AT FILL CAPTURE')

    def test_cover_exit_after_reservation_vetoes_the_fill(self):
        h, db, w = self.short_case()
        self.reserve(db, w, f.LIVE)
        w['SHORT EXIT (COVER EXIT)'] = {'SHRT': f.short_row('SHRT')}  # cover appears after the decision
        calls, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', f.LIVE, LATER, paper_sizer=POLICY)
        self.assertEqual(calls, [])
        self.assertIn('COVER_EXIT_ACTIVE', self.refused(db))

    def test_waiting_reservation_never_refused_before_decision(self):
        h, db, w = self.long_case()
        af.run(db, w, NOW.isoformat(), '16th Oct, 10:30am', f.LIVE, NOW, paper_sizer=POLICY)
        calls, diag, *_ = af.run(db, w, LATER.isoformat(), '16th Oct, 10:31am', f.LIVE, LATER, paper_sizer=POLICY)
        self.assertEqual(db.execute('SELECT state FROM paper_entry_reservations').fetchall(), [('AWAITING_SIZE',)])


class Round2ArchitectureAdmission(ArchitectureReservation):
    def test_architecture_reservation_refused_after_admission_window(self):
        db = self.db()
        orig = self.config
        self.config = lambda: dict(orig(), long=dict(orig()['long'], last_new_call_ist='09:26'))   # one ledger throughout
        try:
            t0 = '2026-10-14T03:55:00+00:00'                           # 09:25 IST: inside the window, reserved
            calls, diag, _ = self.run_at(db, t0, 100)
            self.assertIn('PAPER_ENTRY_RESERVED', [d['reason'] for d in diag])
            decided = datetime.fromisoformat(t0) + timedelta(seconds=5)
            PR.size_pending(db, sizer_for(4321, decided), clock=lambda: decided)
            calls, diag, _ = self.run_at(db, '2026-10-14T03:56:00+00:00', 100.2)    # 09:26 IST: window closed
        finally:
            self.config = orig
        self.assertEqual(calls, [])
        payload = json.loads(db.execute("SELECT payload FROM paper_entry_reservations WHERE state='REFUSED'").fetchone()[0])
        self.assertIn('ADMISSION_WINDOW_CLOSED', payload['reason'])

    def test_architecture_reservation_refused_when_evaluation_rejects_at_fill(self):
        db = self.db()
        t0 = '2026-10-14T03:55:00+00:00'
        self.run_at(db, t0, 100)
        decided = datetime.fromisoformat(t0) + timedelta(seconds=5)
        PR.size_pending(db, sizer_for(4321, decided), clock=lambda: decided)
        from architecture_strategy import run
        rejects = lambda row, fams, side, *a, **k: (None, 'GROUP_SCORING_FAILED_AT_FILL_TEST')
        with patch('architecture_strategy.evaluate', side_effect=rejects):
            calls, diag, _ = run(db, {'BREAKOUT DETECTOR': {'TEST': {'ltp': 100.2}}}, '2026-10-14T03:56:00+00:00',
                                 '14th Oct, 9:26am', self.config(), now=datetime.fromisoformat('2026-10-14T03:56:00+00:00'),
                                 paper_sizer=POLICY)
        self.assertEqual(calls, [])
        payload = json.loads(db.execute("SELECT payload FROM paper_entry_reservations WHERE state='REFUSED'").fetchone()[0])
        self.assertIn('GROUP_SCORING_FAILED_AT_FILL_TEST', payload['reason'])


class Round2MastAdapter(unittest.TestCase):
    """Round-2 S2/S3 through the Chartink MAST adapter (mast_weekly_chartink.run_quotes) on a real temporary book."""
    def setUp(self):
        import mast_core as mc
        import mast_weekly_chartink as mwc
        self.mc, self.mwc = mc, mwc
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / 'book.sqlite3')
        self.b = mc.MastWeeklyBook(self.path, json.loads(mwc.CONFIG.read_text()), 'TEST')
        self.addCleanup(lambda: self.b.db.close())
        d0 = datetime.fromisoformat('2026-09-07').date()
        rows = [{'week_start': (d0 + timedelta(weeks=i)).isoformat(), 'state': st, 'close': 100.0, 'ma': 99.0, 'st': 95.0,
                 'direction': -1, 'reason': None, 'flags': []}
                for i, st in enumerate([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.NEUTRAL, mc.BULL])]
        self.b.ingest_completed('ABC', rows, datetime.fromisoformat('2026-10-10T10:00:00').replace(tzinfo=mc.IST))
        self.sizer_calls = []

    def at(self, hms):
        return datetime.fromisoformat('2026-10-12T' + hms).replace(tzinfo=self.mc.IST)

    def sizer(self, syms, t, policy=None, base=None):
        self.sizer_calls.append(t)
        row = {'as_of': t.isoformat(), 'lot_size': 1, 'stale': False, 'horizons': {
            h: {'liquidity_ceiling': 7404, 'window_minutes': w, 'status': 'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL'}
            for h, w in (('intraday', 5), ('delivery', 30))}}
        return lambda s, h, n: decision(dict(row, as_of=n.isoformat()), h, n)

    def run_at(self, hms, ltp, ltt):
        body = json.dumps({'quotes': {'ABC': {'status': 'OK', 'ltp': ltp, 'ltt': '2026-10-12T' + ltt + '+05:30'}}}).encode()
        now = self.at(hms)
        with patch.object(self.mwc, 'urlopen', side_effect=lambda *a, **k: BytesIO(body)), \
                patch.object(self.mwc, 'captured_quantity', side_effect=AssertionError('no captured average when sized')), \
                patch('paper_quantity.load_policy', return_value=POLICY), \
                patch('paper_quantity.RemoteSizer', side_effect=self.sizer):
            return self.mwc.run_quotes({}, self.b, now, clock=lambda: now)

    def durable(self):
        import sqlite3
        with sqlite3.connect(self.path) as con:
            return [json.loads(r[0]) for r in con.execute('SELECT payload_json FROM positions')]

    def test_decision_reused_next_cycle_and_failed_fill_rolled_back(self):
        r1 = self.run_at('09:15:20', 101.0, '09:15:05')
        self.assertEqual((r1['_paper_quantity']['sized'], r1['_paper_quantity']['filled']), (1, 0))
        real = self.mc.MastWeeklyBook._save
        def failing(book, p, at):
            if 'paper_quantity' in p:
                raise OSError('simulated evidence write failure')
            return real(book, p, at)
        with patch.object(self.mc.MastWeeklyBook, '_save', failing):
            r2 = self.run_at('09:15:35', 101.5, '09:15:21')
        self.assertEqual((r2['ABC'], r2['_paper_quantity']['reused']), ('FILL_ROLLED_BACK', 1))
        self.b.db.commit()
        self.assertEqual(self.durable(), [])
        self.assertEqual([g['state'] for g in self.b.signals()], ['PENDING'])
        r3 = self.run_at('09:15:45', 101.7, '09:15:40')
        self.assertEqual(r3['_paper_quantity']['filled'], 1)
        (p,) = self.durable()
        self.assertEqual((p['quantity'], p['entry_price']), (7404, 101.7))
        self.assertEqual(p['paper_quantity']['decision_at'], self.at('09:15:20').isoformat())
        self.assertIn('paper_quantity_identity', p)
        self.assertEqual(len(self.sizer_calls), 1)


if __name__ == '__main__':
    unittest.main()
