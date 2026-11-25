"""Round-2 review fixes S2/S3 for PAPER_LIQUIDITY_MAX_V1 MAST sizing (19 Nov 2026). Temporary books only; no network.

S2: a SIZED decision is persisted and reused by later polling cycles and after a restart, until fill or expiry.
S3: a sized fill is atomic with its evidence; any failure rolls the whole fill back (signal stays PENDING).
"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qtn import mast_core as mc
from qtn import mast_sized as ms
from qtn import paper_quantity as pq
from tests.test_mast_weekly import CFG, ist, st_rows
from tests.test_paper_quantity import row

POLICY = {'id': pq.ID, 'enabled': True, 'effective_from': '2026-10-01'}
IDENT = {'identity_hash': 'round2-test'}


def ok(ltp, ltt):
    return {'status': 'OK', 'ltp': ltp, 'ltt': '2026-10-12T' + ltt + '+05:30'}


class Book:
    def __init__(self, test):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        self.path = str(Path(self.dir.name) / 'book.sqlite3')
        self.open()
        self.b.ingest_completed('ABC', st_rows([mc.BEAR, mc.BEAR, mc.NEUTRAL, mc.NEUTRAL, mc.BULL]), ist('2026-10-10T10:00:00'))
        self.sizer_calls = []

    def open(self):
        self.b = mc.MastWeeklyBook(self.path, CFG, 'TEST')
        return self.b

    def sizer_for(self, syms, t):
        self.sizer_calls.append(t)
        return lambda s, h, n: pq.decision(dict(row(), as_of=n.isoformat()), h, n)

    def cycle(self, stamp, quote):
        now = ist('2026-10-12T' + stamp)
        return ms.run_sized(self.b, {'ABC'}, lambda syms: {'ABC': quote}, lambda: now, self.sizer_for, IDENT)

    def reader(self, sql, args=()):
        """An independent connection: only what is durably committed."""
        with sqlite3.connect(self.path) as con:
            return con.execute(sql, args).fetchall()

    def durable_positions(self):
        return [json.loads(r[0]) for r in self.reader('SELECT payload_json FROM positions')]

    def reservations(self):
        return self.reader('SELECT decision_at, state FROM paper_mast_reservations ORDER BY decision_at')


class S2PersistedDecision(unittest.TestCase):
    def test_decision_reused_by_next_cycle_and_fills_on_later_trade(self):
        k = Book(self)
        _, _, i1 = k.cycle('09:15:20', ok(101.0, '09:15:05'))          # trade before decision: wait, keep decision
        self.assertEqual((i1['sized'], i1['filled']), (1, 0))
        self.assertEqual(k.reservations(), [(ist('2026-10-12T09:15:20').isoformat(), 'SIZED')])
        _, _, i2 = k.cycle('09:15:35', ok(101.5, '09:15:21'))
        self.assertEqual((i2['reused'], i2['sized'], i2['filled']), (1, 0, 1))
        self.assertEqual(len(k.sizer_calls), 1, 'no second capacity request while the frozen decision is live')
        (p,) = k.durable_positions()
        self.assertEqual(p['paper_quantity']['decision_at'], ist('2026-10-12T09:15:20').isoformat())
        self.assertEqual((p['entry_price'], p['quantity'], p['paper_quantity_identity']), (101.5, 7404, IDENT))
        self.assertEqual(k.reservations(), [(ist('2026-10-12T09:15:20').isoformat(), 'FILLED')])

    def test_restart_recovers_the_frozen_decision(self):
        k = Book(self)
        k.cycle('09:15:20', ok(101.0, '09:15:05'))
        k.b.db.close()
        k.open()                                                         # process restart: same book file
        _, _, info = k.cycle('09:15:40', ok(102.0, '09:15:30'))
        self.assertEqual((info['reused'], info['filled']), (1, 1))
        self.assertEqual(len(k.sizer_calls), 1)
        (p,) = k.durable_positions()
        self.assertEqual(p['paper_quantity']['decision_at'], ist('2026-10-12T09:15:20').isoformat())
        k.b.db.close()

    def test_expired_decision_is_closed_then_replaced(self):
        k = Book(self)
        k.cycle('09:15:20', ok(101.0, '09:15:05'))
        _, _, i2 = k.cycle('09:16:25', ok(101.2, '09:16:24'))          # 65 s later: old decision expired
        self.assertEqual((i2['expired'], i2['sized'], i2['filled']), (1, 1, 0))
        _, _, i3 = k.cycle('09:16:40', ok(101.4, '09:16:30'))
        self.assertEqual(i3['filled'], 1)
        (p,) = k.durable_positions()
        self.assertEqual(p['paper_quantity']['decision_at'], ist('2026-10-12T09:16:25').isoformat())
        self.assertEqual([s for _, s in k.reservations()], ['EXPIRED', 'FILLED'])

    def test_unknown_size_is_not_persisted_and_retried(self):
        k = Book(self)
        now = ist('2026-10-12T09:15:20')
        ms.run_sized(k.b, {'ABC'}, lambda s: {'ABC': ok(101.0, '09:15:05')}, lambda: now,
                     lambda s, t: (lambda *a: pq.decision(None, 'delivery', now)), IDENT)
        self.assertEqual(k.reservations(), [])
        _, _, info = k.cycle('09:15:35', ok(101.5, '09:15:21'))
        self.assertEqual((info['sized'], info['filled']), (1, 0))        # fresh decision 09:15:35; trade older: wait

    def test_explicit_non_ok_status_never_used_statusless_goes_to_frozen_checks(self):
        k = Book(self)
        k.cycle('09:15:20', ok(101.0, '09:15:05'))
        _, _, info = k.cycle('09:15:35', dict(ok(101.5, '09:15:21'), status='STALE'))
        self.assertEqual(info['filled'], 0)
        stale = {'ltp': 101.5, 'ltt': '2026-10-12T09:13:00+05:30'}        # no status, but older than quote_max_age_s
        _, _, info = k.cycle('09:15:40', stale)
        self.assertEqual(info['filled'], 0)
        self.assertEqual(k.durable_positions(), [])


class S3AtomicEvidence(unittest.TestCase):
    def sized(self, k):
        k.cycle('09:15:20', ok(101.0, '09:15:05'))                      # persisted SIZED decision at 09:15:20

    def assert_rolled_back(self, k):
        k.b.db.commit()                       # any later commit (e.g. the next cycle's exits) must not publish a half fill
        self.assertEqual(k.durable_positions(), [])
        self.assertEqual(k.reader("SELECT state FROM signals"), [('PENDING',)])
        self.assertEqual(k.reader("SELECT COUNT(*) FROM events WHERE kind='ENTERED'"), [(0,)])
        self.assertEqual([s for _, s in k.reservations()], ['SIZED'])

    def test_evidence_save_failure_commits_nothing_then_retry_fills_once_with_evidence(self):
        k = Book(self)
        self.sized(k)
        real = mc.MastWeeklyBook._save
        def failing(book, p, at):
            if 'paper_quantity' in p:
                raise OSError('simulated evidence write failure')
            return real(book, p, at)
        with patch.object(mc.MastWeeklyBook, '_save', failing):
            out, _, info = k.cycle('09:15:35', ok(101.5, '09:15:21'))
        self.assertEqual(out['ABC'], 'FILL_ROLLED_BACK')
        self.assertIn('OSError', info['fill_errors'][0]['error'])
        self.assert_rolled_back(k)
        _, _, info = k.cycle('09:15:40', ok(101.6, '09:15:36'))        # retry inside the same window
        self.assertEqual(info['filled'], 1)
        (p,) = k.durable_positions()
        self.assertEqual((p['quantity'], p['entry_price']), (7404, 101.6))
        for key in ('paper_quantity', 'paper_quantity_identity', 'paper_fill'):
            self.assertIn(key, p)
        self.assertEqual([s for _, s in k.reservations()], ['FILLED'])

    def test_review_injection_on_enter_leaves_no_committed_fill_and_signal_pending(self):
        """Astra's S3 injection, verbatim, on mast_sized.enter: with the atomic fix nothing is committed."""
        k = Book(self)
        b = k.b
        sig = b.signals('PENDING')[0]
        now = ist('2026-10-12T09:15:20')
        d = pq.decision(dict(row(), as_of=now.isoformat()), 'delivery', now)
        original = b._save
        def fail_audit(p, t):
            if 'paper_quantity' in p:
                raise OSError('simulated sizing-evidence save failure')
            return original(p, t)
        with patch.object(b, '_save', side_effect=fail_audit):
            with self.assertRaises(OSError):
                ms.enter(b, 'ABC', ok(101.0, '09:15:21'), ist('2026-10-12T09:15:22'), sig, d, 'identity')
        b.db.commit()                                                    # a later commit publishes nothing half-done
        for p in k.durable_positions():                                  # the review's own assertions (vacuous here)
            self.assertIn('paper_quantity', p)
        self.assertEqual(k.durable_positions(), [])
        self.assertEqual(k.reader("SELECT state FROM signals"), [('PENDING',)])
        ms.enter(b, 'ABC', ok(101.0, '09:15:21'), ist('2026-10-12T09:15:22'), sig, d, 'identity')
        (p,) = k.durable_positions()
        self.assertEqual((p['paper_quantity_identity'], p['quantity']), ('identity', 7404))

    def test_failure_after_the_position_write_also_rolls_back(self):
        k = Book(self)
        self.sized(k)
        real = mc.MastWeeklyBook._event
        def failing(book, at, kind, symbol, **d):
            if kind == 'ENTERED':
                raise sqlite3.OperationalError('disk I/O error')
            return real(book, at, kind, symbol, **d)
        with patch.object(mc.MastWeeklyBook, '_event', failing):
            out, _, info = k.cycle('09:15:35', ok(101.5, '09:15:21'))
        self.assertEqual(out['ABC'], 'FILL_ROLLED_BACK')
        self.assert_rolled_back(k)

    def test_every_write_of_the_sized_position_carries_evidence(self):
        k = Book(self)
        self.sized(k)
        seen = []
        real = mc.MastWeeklyBook._save
        def spy(book, p, at):
            seen.append(json.loads(json.dumps(p, default=str)))
            return real(book, p, at)
        with patch.object(mc.MastWeeklyBook, '_save', spy):
            k.cycle('09:15:35', ok(101.5, '09:15:21'))
        mine = [p for p in seen if p.get('signal_id')]
        self.assertGreaterEqual(len(mine), 1)
        for p in mine:
            self.assertEqual(p['paper_quantity']['quantity'], p['quantity'])
            self.assertEqual(p['paper_quantity_identity'], IDENT)

    def test_shadow_attributes_restored_after_failure(self):
        k = Book(self)
        self.sized(k)
        with patch.object(mc.MastWeeklyBook, '_save', side_effect=OSError('x')):
            k.cycle('09:15:35', ok(101.5, '09:15:21'))
        self.assertNotIn('_save', k.b.__dict__)
        self.assertNotIn('signals', k.b.__dict__)


class AdapterEntryPoint(unittest.TestCase):
    """Native adapter mast_weekly.run_once (policy active) drives the same S2/S3 behaviour."""
    def run_once(self, k, stamp, quote):
        from qtn import mast_weekly as mw
        now = ist('2026-10-12T' + stamp)
        with patch.object(mw, 'fetch_quotes', return_value={'ABC': quote}), \
                patch('qtn.paper_quantity.load_policy', return_value=POLICY), \
                patch('qtn.paper_quantity.remote_for', side_effect=k.sizer_for):
            return mw.run_once({}, k.b, clock=lambda: now)

    def test_run_once_reuses_decision_and_rolls_back_failed_fill(self):
        k = Book(self)
        r1 = self.run_once(k, '09:15:20', ok(101.0, '09:15:05'))
        self.assertEqual(r1['_paper_quantity']['sized'], 1)
        real = mc.MastWeeklyBook._save
        def failing(book, p, at):
            if 'paper_quantity' in p:
                raise OSError('simulated')
            return real(book, p, at)
        with patch.object(mc.MastWeeklyBook, '_save', failing):
            r2 = self.run_once(k, '09:15:35', ok(101.5, '09:15:21'))
        self.assertEqual((r2['ABC'], r2['_paper_quantity']['reused']), ('FILL_ROLLED_BACK', 1))
        self.assertEqual(k.durable_positions(), [])
        r3 = self.run_once(k, '09:15:45', ok(101.7, '09:15:40'))
        self.assertEqual(r3['_paper_quantity']['filled'], 1)
        (p,) = k.durable_positions()
        self.assertEqual(p['paper_quantity']['decision_at'], ist('2026-10-12T09:15:20').isoformat())
        self.assertEqual(len(k.sizer_calls), 1)


if __name__ == '__main__':
    unittest.main()
