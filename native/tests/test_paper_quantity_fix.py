"""Review fix R1-R4 for PAPER_LIQUIDITY_MAX_V1 (19 Nov 2026). Temporary/in-memory data only; no network."""
import json
import tempfile
import threading
import time
import unittest
from datetime import timedelta, datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from qtn import paper_quantity as pq
from qtn.paper_quantity import decision, ID
from tests.test_paper_quantity import row, NOW

POLICY = {'id': ID, 'enabled': True, 'effective_from': '2026-11-19'}


# ---------------------------------------------------------------- R1 Native Main
class R1Native(unittest.TestCase):
    def runner(self, known):
        from qtn.engine import StrategyRunner
        from qtn.ledger import Ledger
        from tests.test_engine import MAIN, D
        r = StrategyRunner(MAIN, Ledger(':memory:'), D)
        r.quantity_sizer = lambda *a: decision(dict(row(), as_of=known.isoformat()), 'intraday', known)
        return r

    def reserve(self, known=None):
        from tests.test_review_p1 import open_long, at
        known = known or at(10, 0, 5)
        r = self.runner(known)
        _, opened = open_long(r)
        self.assertEqual(opened, [])                      # boundary only reserves
        self.assertEqual(len(r.pending_entries), 1)
        return r, known

    def test_replacement_for_review_R1_entry_not_before_sizing(self):
        """Same assertion as review R1, driven through the corrected contract: the fill is a LATER trade."""
        from tests.test_review_p1 import q, at
        r, known = self.reserve()
        r.on_quote('AAA', q(105.2, at(10, 0, 6)), [], 'x', 90)
        (p,) = r.positions.values()
        self.assertGreaterEqual(pq.moment(p['entry_time']), pq.moment(p['paper_quantity']['decision_at']))
        self.assertEqual(p['entry_price'], 105.2)         # price provenance: the later trade, not the boundary 105.0
        self.assertEqual(p['paper_fill']['decision_reference']['ltp'], 105.0)
        self.assertEqual(p['quantity'], 1234)
        self.assertEqual(p['stop_since'], at(10, 0, 6).isoformat())

    def test_trade_at_or_before_decision_does_not_fill(self):
        from tests.test_review_p1 import q, at
        r, known = self.reserve()
        r.on_quote('AAA', q(105.1, at(10, 0, 4)), [], 'x', 90)
        r.on_quote('AAA', q(105.1, known), [], 'x', 90)    # same instant: not after
        self.assertEqual(r.positions, {})
        self.assertEqual(len(r.pending_entries), 1)
        r.on_quote('AAA', q(105.1, known + timedelta(microseconds=1)), [], 'x', 90)
        self.assertEqual(len(r.positions), 1)

    def test_pre_decision_stop_touch_is_never_used(self):
        from tests.test_review_p1 import q, at
        r, known = self.reserve()
        stop = r.pending_entries[next(iter(r.pending_entries))]['plan']['initial_stop']
        r.on_quote('AAA', q(stop - 1, at(10, 0, 4)), [], 'x', 90)   # before the decision: ignored
        r.on_quote('AAA', q(105.2, at(10, 0, 7)), [], 'x', 90)
        (p,) = r.positions.values()
        self.assertFalse(p['return_frozen'])
        self.assertEqual(p['mae_pct'], 0.0)

    def test_reservation_expires_without_later_trade(self):
        from tests.test_review_p1 import q, at
        r, known = self.reserve()
        r.on_quote('AAA', q(105.2, known + timedelta(seconds=61)), [], 'x', 90)
        self.assertEqual(r.positions, {})
        self.assertEqual(r.pending_entries, {})
        self.assertEqual(r.calls['long|AAA' if 'long|AAA' in r.calls else next(iter(r.calls))]['paper_entry_state'],
                         'PAPER_ENTRY_EXPIRED_NO_LATER_TRADE')

    def test_fill_price_outside_plan_is_refused(self):
        from tests.test_review_p1 import q, at
        r, known = self.reserve()
        c = next(iter(r.pending_entries.values()))
        r.on_quote('AAA', q(c['plan']['initial_stop'] - 0.5, at(10, 0, 6)), [], 'x', 90)
        self.assertEqual(r.positions, {})
        self.assertEqual(r.pending_entries, {})

    def test_session_boundary_trade_does_not_fill(self):
        from tests.test_review_p1 import q
        r, known = self.reserve()
        nxt = known + timedelta(days=1)
        r.on_quote('AAA', q(105.2, nxt), [], 'x', 90)
        self.assertEqual(r.positions, {})

    def test_reservation_blocks_duplicate_and_counts_toward_limits(self):
        from tests.test_review_p1 import inject, long_snap, at, FAMS
        r, known = self.reserve()
        B = at(10, 5)
        inject(r, 'AAA', B, FAMS)
        r.evaluate_bucket('AAA', 'NSE_EQ|A', B, long_snap(), {'ltp': 105.0, 'recv': B + timedelta(seconds=3), 'ltt': B + timedelta(seconds=3)}, True, B + timedelta(seconds=4))
        self.assertIn('PAPER_ENTRY_PENDING', next(iter(r.calls.values()))['last_funnel']['reasons'])

    def test_sizer_exception_is_unknown_and_never_fallback(self):
        from tests.test_review_p1 import open_long
        from qtn.engine import StrategyRunner
        from qtn.ledger import Ledger
        from tests.test_engine import MAIN, D
        r = StrategyRunner(MAIN, Ledger(':memory:'), D)
        def boom(*a):
            raise AttributeError('bad nested payload')
        r.quantity_sizer = boom
        _, opened = open_long(r)
        self.assertEqual((opened, r.positions, r.pending_entries), ([], {}, {}))

    def test_existing_position_exits_through_sizing_outage_and_keeps_quantity(self):
        from tests.test_review_p1 import open_long, q, at
        from qtn.engine import StrategyRunner
        from qtn.ledger import Ledger
        from tests.test_engine import MAIN, D
        r = StrategyRunner(MAIN, Ledger(':memory:'), D)
        _, (p,) = open_long(r)                              # opened before activation: legacy 100
        r.quantity_sizer = lambda *a: (_ for _ in ()).throw(RuntimeError('capacity down'))
        r.on_quote('AAA', q(p['initial_stop'] - 1, at(10, 1)), [], 'x', 90)
        self.assertTrue(p['return_frozen'])
        self.assertEqual(p['quantity'], 100)
        self.assertNotIn('paper_quantity', p)

    def test_desk_routes_trades_to_reserved_symbol(self):
        from qtn.desk import Desk
        from qtn.config import Config
        from qtn.ledger import Ledger
        from tests.test_engine import MAIN, D
        from tests.test_review_p1 import open_long, at, known_fields
        desk = Desk(Config({'HOME': '/tmp'}), Ledger(':memory:'), [{'symbol': 'AAA', 'instrument_key': 'NSE_EQ|A'}],
                    [MAIN], D, 'fixture', known_fields())
        r = desk.runners[0]
        known = at(10, 0, 5)
        r.quantity_sizer = lambda *a: decision(dict(row(), as_of=known.isoformat()), 'intraday', known)
        open_long(r)
        self.assertEqual(len(r.pending_entries), 1)
        desk.on_quote({'key': 'NSE_EQ|A', 'ltp': 105.3, 'recv': at(10, 0, 8), 'ltt': at(10, 0, 8)})
        (p,) = r.positions.values()
        self.assertEqual((p['entry_price'], p['quantity']), (105.3, 1234))


# ---------------------------------------------------------------- R2 validation and containment
class R2Validation(unittest.TestCase):
    def test_every_container_level_malformed_is_unknown(self):
        good = row()
        bads = [None, [], 'x', 3, {'stale': False}]
        cases = list(bads)
        for v in bads:
            cases.append(dict(good, horizons=v))
            cases.append(dict(good, horizons={'intraday': v}))
        cases += [dict(good, as_of='broken'), dict(good, as_of='2026-11-19T05:00:00'), dict(good, as_of=5),
                  dict(good, lot_size='1'), dict(good, stale='false'),
                  dict(good, horizons={'intraday': dict(good['horizons']['intraday'], liquidity_ceiling=12.0)}),
                  dict(good, horizons={'intraday': dict(good['horizons']['intraday'], status=None)}),
                  dict(good, horizons={'intraday': dict(good['horizons']['intraday'], window_minutes=None)}),
                  dict(good, symbol='OTHER')]
        for c in cases:
            with self.subTest(c=c):
                d = decision(c, 'intraday', NOW, symbol='AAA')
                self.assertEqual((d['status'], d['quantity']), ('UNKNOWN', None))
                self.assertTrue(d['reason'])

    def test_bad_clock_and_horizon_are_unknown(self):
        self.assertIsNone(decision(row(), 'intraday', '2026-11-19T05:00')['quantity'])
        self.assertIsNone(decision(row(), 'weekly', NOW)['quantity'])

    def _remote(self, body, symbols=('AAA', 'BBB')):
        with patch('qtn.paper_quantity.urlopen', side_effect=lambda url, timeout: BytesIO(body)):
            return pq.RemoteSizer(list(symbols), NOW, POLICY)

    def test_broken_json_and_bad_payload_shapes(self):
        for body in [b'{broken', b'[]', b'{"rows": []}', b'{"rows": "x"}', b'null']:
            with self.subTest(body=body):
                r = self._remote(body)
                self.assertEqual(r('AAA', 'intraday', NOW)['status'], 'UNKNOWN')

    def test_one_bad_symbol_among_good(self):
        body = json.dumps({'rows': {'AAA': row(), 'BBB': 'oops', 'CCC': dict(row(), horizons={'intraday': None})},
                           'policy': {}}).encode()
        r = self._remote(body, ('AAA', 'BBB', 'CCC', 'DDD'))
        self.assertEqual(r('AAA', 'intraday', NOW)['quantity'], 1234)
        for s in ('BBB', 'CCC', 'DDD'):
            self.assertIsNone(r(s, 'intraday', NOW)['quantity'])

    def test_safe_boundary_contains_sizer_faults(self):
        self.assertIsNone(pq.safe(lambda *a: 1 / 0, 'A', 'intraday', NOW)['quantity'])
        self.assertIsNone(pq.safe(lambda *a: 'str', 'A', 'intraday', NOW)['quantity'])


class _Hang:
    def __init__(self, release, body=False):
        self.release, self.body = release, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        self.release.wait(5)
        return b''


class R3Deadlines(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()

    def tearDown(self):
        self.release.set()
        deadline = time.monotonic() + 5
        while pq._live[0] and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_hung_headers_bounded_by_total_deadline(self):
        def hang(url, timeout):
            self.release.wait(5)
            raise TimeoutError('released')
        t0 = time.monotonic()
        with patch('qtn.paper_quantity.urlopen', side_effect=hang):
            r = pq.RemoteSizer(['S%03d' % i for i in range(450)], NOW, POLICY, deadline_s=0.3)
        self.assertLess(time.monotonic() - t0, 1.0)       # three batches, ONE deadline
        self.assertIsNone(r('S000', 'intraday', NOW)['quantity'])
        self.assertEqual([b['ok'] for b in r.batches], [False, False, False])

    def test_hung_body_bounded(self):
        t0 = time.monotonic()
        with patch('qtn.paper_quantity.urlopen', side_effect=lambda url, timeout: _Hang(self.release)):
            r = pq.RemoteSizer(['AAA'], NOW, POLICY, deadline_s=0.3)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertIsNone(r('AAA', 'intraday', NOW)['quantity'])

    def test_live_fetch_threads_are_bounded(self):
        def hang(url, timeout):
            self.release.wait(5)
            raise TimeoutError('released')
        with patch('qtn.paper_quantity.urlopen', side_effect=hang):
            for _ in range(pq.MAX_LIVE_FETCHES + 2):
                r = pq.RemoteSizer(['AAA'], NOW, POLICY, deadline_s=0.05)
        self.assertLessEqual(pq._live[0], pq.MAX_LIVE_FETCHES)
        self.assertIn('backlog', r('AAA', 'intraday', NOW)['reason'])


# ---------------------------------------------------------------- R3 MAST ordering (Native adapter)
class R3Mast(unittest.TestCase):
    def test_replacement_for_review_R3_exits_before_capacity(self):
        """Review R3 fake book, with the policy active (the corrected adapter only sizes under an active policy)."""
        from qtn import mast_weekly as mast
        order = []
        book = SimpleNamespace(expire_due=lambda *a: None, signals=lambda *a: [{'symbol': 'NEW', 'side': 'long', 'id': 1}],
                               positions=lambda *a: [{'symbol': 'OPEN'}], _intraday=lambda side: False,
                               on_quote=lambda symbol, *a, **k: order.append('exit:' + symbol))
        def capacity(*a, **k):
            order.append('capacity-network')
            return lambda *a: {'quantity': None, 'reason': 'unavailable'}
        quotes = {s: {'status': 'OK'} for s in ('NEW', 'OPEN')}
        with patch.object(mast, 'fetch_quotes', return_value=quotes), patch('qtn.paper_quantity.remote_for', side_effect=capacity), \
                patch('qtn.paper_quantity.load_policy', return_value=POLICY):
            mast.run_once({}, book, clock=lambda: NOW)
        self.assertLess(order.index('exit:OPEN'), order.index('capacity-network'), order)
        self.assertLess(order.index('exit:NEW'), order.index('capacity-network'), order)

    def test_absent_policy_keeps_legacy_loop_and_never_requests_capacity(self):
        from qtn import mast_weekly as mast
        calls = []
        book = SimpleNamespace(expire_due=lambda *a: None, signals=lambda *a: [{'symbol': 'NEW'}],
                               positions=lambda *a: [{'symbol': 'OPEN'}],
                               on_quote=lambda *a, **k: calls.append((a, k)))
        with patch.object(mast, 'fetch_quotes', return_value={}) as f, \
                patch('qtn.paper_quantity.remote_for', side_effect=AssertionError('no capacity without policy')), \
                patch('qtn.paper_quantity.load_policy', return_value=None):
            mast.run_once({}, book, clock=lambda: NOW)
        self.assertEqual(f.call_count, 1)
        self.assertEqual([k for _, k in calls], [{}, {}])
        self.assertEqual([a[0] for a, _ in calls], ['NEW', 'OPEN'])

    def _book(self):
        from tests.test_mast_weekly import mc, CFG, st_rows, ist
        b = mc.MastWeeklyBook(str(Path(tempfile.mkdtemp()) / 'mast.sqlite3'), CFG, 'TEST')
        b.ingest_completed('ABC', st_rows([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.NEUTRAL, mc.BULL]), ist('2026-10-10T10:00:00'))
        return b, mc, ist

    def _clock(self, start):
        t = [start]
        def clock():
            t[0] = t[0] + timedelta(seconds=1)
            return t[0]
        return clock

    def test_real_book_long_fills_after_sizing_with_delivery_target(self):
        from qtn import mast_sized
        b, mc, ist = self._book()
        try:
            clock = self._clock(ist('2026-10-12T09:15:20'))
            n = [0]
            def fetch(syms):
                n[0] += 1
                t = ist('2026-10-12T09:15:05') if n[0] == 1 else ist('2026-10-12T09:15:23.500000')   # after decision (:23), before fill clock (:24)
                return {s: {'status': 'OK', 'ltp': 101.0 + n[0], 'ltt': t.isoformat()} for s in syms}
            def sizer_for(syms, now):
                return lambda s, h, t: decision(dict(row(), as_of=now.isoformat()), h, t)
            out, _, info = mast_sized.run_sized(b, {'ABC'}, fetch, clock, sizer_for, {'identity_hash': 'x'})
            (p,) = b.positions()
            self.assertEqual((p['quantity'], p['entry_price'], p['quantity_source']), (7404, 103.0, ID))
            self.assertGreater(pq.moment(p['entry_quote_time']), pq.moment(p['paper_quantity']['decision_at']))
            self.assertEqual(info['filled'], 1)
        finally:
            b.db.close()

    def test_capacity_failure_keeps_signal_pending_and_exit_still_runs(self):
        from qtn import mast_sized
        from tests.test_mast_weekly import st_rows
        b, mc, ist = self._book()
        try:
            b.ingest_completed('XYZ', st_rows([mc.BULL, mc.BULL, mc.NEUTRAL, mc.NEUTRAL, mc.BEAR]), ist('2026-10-10T10:00:00'))
            # open the XYZ short with an explicit quantity, then square it off while ABC's entry has no capacity
            b.on_quote('XYZ', {'ltp': 99.0, 'ltt': '2026-10-12T09:15:05+05:30'}, ist('2026-10-12T09:15:20'), 50, 'test')
            clock = self._clock(ist('2026-10-12T15:20:10'))
            fetch = lambda syms: {s: {'status': 'OK', 'ltp': 96.0, 'ltt': '2026-10-12T15:20:01+05:30'} for s in syms}
            def down(syms, now):
                raise TimeoutError('capacity hung')
            mast_sized.run_sized(b, {'ABC', 'XYZ'}, fetch, clock, down, {})
            x = [p for p in b.positions() if p['symbol'] == 'XYZ'][0]
            self.assertEqual((x['state'], x['quantity']), ('EXITED', 50))
            self.assertEqual([g['symbol'] for g in b.signals('PENDING')], ['ABC'])
            exited = b.db.execute("SELECT COUNT(*) FROM events WHERE kind='EXITED'").fetchone()[0]
            self.assertEqual(exited, 1)                    # exit applied once
        finally:
            b.db.close()

    def test_no_trade_after_sizing_leaves_pending(self):
        from qtn import mast_sized
        b, mc, ist = self._book()
        try:
            clock = self._clock(ist('2026-10-12T09:15:20'))
            fetch = lambda syms: {s: {'status': 'OK', 'ltp': 101.0, 'ltt': '2026-10-12T09:15:05+05:30'} for s in syms}
            sizer_for = lambda syms, now: (lambda s, h, t: decision(dict(row(), as_of=now.isoformat()), h, t))
            mast_sized.run_sized(b, {'ABC'}, fetch, clock, sizer_for, {})
            self.assertEqual(b.positions(), [])
            self.assertTrue(b.signals('PENDING'))
        finally:
            b.db.close()


# ---------------------------------------------------------------- R4 identity
class R4Identity(unittest.TestCase):
    IDENTITY_FILES = ('core_paper.py', 'core_runtime.py', 'fees.py', 'holding_rules.py', 'holding_evidence.py', 'mast_core.py')

    def desk(self):
        return SimpleNamespace(lock=threading.RLock(), session_cal=None, provider='fixture', daily={}, bars={}, runners=[])

    def test_core_v1_1_identity_files_byte_identical(self):
        from qtn.core_runtime import files_hash, CORE_MODULES
        from qtn.core_sized import V1_1_IMPLEMENTATION
        self.assertEqual(tuple(CORE_MODULES), self.IDENTITY_FILES)
        self.assertEqual(files_hash(CORE_MODULES), V1_1_IMPLEMENTATION)

    def _hash(self, tmp, name, files=None, policy=POLICY):
        from qtn.core_sized import SizedCoreRuntime
        import qtn.core_sized as cs
        ctx = patch.object(cs, 'sizing_files', return_value=files) if files else patch.object(cs, 'sizing_files', cs.sizing_files)
        with ctx:
            c = SizedCoreRuntime(self.desk(), Path(tmp) / (name + '.sqlite3'), threading.Event(), start=False,
                                 sizing_policy=policy, sizer=lambda *a: None)
        try:
            return c.book.hash
        finally:
            c.book.close()

    def test_replacement_for_review_R4_sizing_code_and_parameters_change_identity(self):
        from qtn.core_runtime import CoreRuntime
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / 'v1', Path(tmp) / 'v2'
            a.mkdir(); b.mkdir()
            (a / 'paper_quantity.py').write_text('x=1'); (b / 'paper_quantity.py').write_text('x=2')
            h1 = self._hash(tmp, 'a', [a / 'paper_quantity.py'])
            h2 = self._hash(tmp, 'b', [b / 'paper_quantity.py'])
            h3 = self._hash(tmp, 'c', [a / 'paper_quantity.py'], dict(POLICY, effective_from='2026-11-20'))
            h1again = self._hash(tmp, 'd', [a / 'paper_quantity.py'])
            self.assertEqual(len({h1, h2, h3}), 3)
            self.assertEqual(h1, h1again)                  # restart reproduces the same identity
            legacy = CoreRuntime(self.desk(), Path(tmp) / 'legacy.sqlite3', threading.Event(), start=False)
            try:
                self.assertNotIn(legacy.book.hash, {h1, h2, h3})
                self.assertNotIn('paper_quantity', legacy.book.policy)
                self.assertEqual(legacy.book.policy['quantity_rule'], 'SOURCE_RUNNER_QUANTITY')
            finally:
                legacy.book.close()

    def test_absent_policy_identity_is_unchanged_v1_1(self):
        from qtn.core_runtime import CoreRuntime
        with tempfile.TemporaryDirectory() as tmp:
            hs = []
            for n in ('x', 'y'):
                d = self.desk()
                d.paper_quantity_policy = POLICY          # ignored by plain V1.1 (only SizedCoreRuntime uses it)
                c = CoreRuntime(d, Path(tmp) / (n + '.sqlite3'), threading.Event(), start=False)
                hs.append(c.book.hash); c.book.close()
            self.assertEqual(hs[0], hs[1])

    def test_guard_refuses_changed_v1_1_implementation(self):
        import qtn.core_sized as cs
        from qtn.core_sized import SizedCoreBook, sized_policy
        with patch.object(cs.core_runtime, 'files_hash', return_value='different'):
            with self.assertRaises(RuntimeError):
                SizedCoreBook(':memory:', sized_policy(POLICY))


class SizedCore(unittest.TestCase):
    def book(self):
        from qtn.core_sized import SizedCoreBook, sized_policy
        return SizedCoreBook(Path(tempfile.mkdtemp()) / 'book.sqlite3', sized_policy(POLICY))

    def test_arm_specific_integer_quantities(self):
        from tests.test_core_paper import candidate, T, q
        b = self.book()
        try:
            r = dict(row(), as_of=T.isoformat())
            c = candidate(); c.update(paper_quantity={h: decision(r, h, T) for h in ('intraday', 'delivery')})
            b.boundary([c], T); b.observe_quote(q(), T + timedelta(seconds=1))
            ps = b.positions(method='score')
            self.assertEqual({p['arm']: p['quantity'] for p in ps}, {'intraday_long': 1234, 'delivery_long': 7404})
            for p in ps:
                self.assertIs(type(p['quantity']), int)
                self.assertEqual(p['quantity_source'], ID)
                self.assertEqual(p['paper_quantity_identity'], b.policy['paper_quantity']['identity_hash'])
            self.assertTrue(all(a['quantity_rule'] == ID for a in b.accounts(T) if a['config_hash'] == b.hash))
        finally:
            b.close()

    def test_missing_sizing_blocks_and_never_uses_source_quantity(self):
        from tests.test_core_paper import candidate, T, q
        b = self.book()
        try:
            b.boundary([candidate()], T); b.observe_quote(q(), T + timedelta(seconds=1))
            self.assertEqual(b.positions(method='score'), [])
        finally:
            b.close()

    def test_capacity_age_checked_at_fill(self):
        from tests.test_core_paper import candidate, T
        b = self.book()
        try:
            c = candidate(); c['paper_quantity'] = {'intraday': decision(dict(row(), as_of=T.isoformat()), 'intraday', T)}
            cfg, product = b.policy, 'INTRADAY'
            n = T + timedelta(seconds=60)
            self.assertEqual(b._qty(c, 100, cfg, product), 1234)
            n = T + timedelta(seconds=61)
            self.assertEqual(b._qty(c, 100, cfg, product), 0)
            n = T - timedelta(seconds=1)
            self.assertEqual(b._qty(c, 100, cfg, product), 0)
        finally:
            b.close()

    def test_old_version_reservation_keeps_its_legacy_quantity(self):
        from qtn.core_paper import CoreBook
        from tests.test_core_paper import candidate, T, q
        path = Path(tempfile.mkdtemp()) / 'book.sqlite3'
        old = CoreBook(path)
        old.boundary([candidate()], T)                    # V1.1 reservation pending with source quantity 100
        old.close()
        from qtn.core_sized import SizedCoreBook, sized_policy
        b = SizedCoreBook(path, sized_policy(POLICY))
        try:
            b.observe_quote(q(), T + timedelta(seconds=1))
            ps = [p for p in b.positions() if p['config_hash'] != b.hash]
            self.assertTrue(ps)
            self.assertEqual({p['quantity'] for p in ps}, {100})
            self.assertTrue(all('paper_quantity' not in p for p in ps))
        finally:
            b.close()


if __name__ == '__main__':
    unittest.main()
