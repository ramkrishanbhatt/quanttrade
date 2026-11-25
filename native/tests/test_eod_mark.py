"""EOD_MARK_V1: end-of-session valuation marks for open Core / MAST positions (display + valuation only).

F&O (closing-auction) stocks have no continuous trades 15:15-15:28; the session close is the auction print in the 15:29
bar. A quote frozen at 15:14:59 must never be shown as a fresh close. Nothing here may change a trading rule, a stored
ledger row, the Core V1.1 identity or the frozen exit-sprint config."""
import copy
import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from qtn import eod_mark as em
from qtn.core_accounting import account_returns
from qtn.timeutil import IST

D = date(2026, 11, 23)


def t(hm, d=D, s=0):
    h, m = map(int, hm.split(':'))
    return datetime(d.year, d.month, d.day, h, m, s, tzinfo=IST)


def bar(hm, close, vol, d=D):
    return (t(hm, d), close, vol)


AFTER = t('16:20')
# MARUTI 23 Nov 2026: last continuous trade 15:14:59 @ 14071, flat zero-volume bars, auction print 15:29 @ 14010
MARUTI_BARS = [bar('15:13', 14082.0, 4510), bar('15:14', 14071.0, 3109)] + \
              [bar('15:%02d' % m, 14071.0, 0) for m in range(19, 29)] + [bar('15:29', 14010.0, 29392)]


class Resolve(unittest.TestCase):
    def test_auction_print_replaces_stale_1514_quote(self):
        m = em.resolve(ltp=14071.0, ltt=t('15:14', s=59), bars=MARUTI_BARS, eligible=True, session=D, now=AFTER)
        self.assertEqual(m['source'], em.AUCTION_1529)
        self.assertTrue(m['usable'])
        self.assertEqual(m['price'], 14010.0)
        self.assertEqual(m['basis'], '1m bar')
        self.assertEqual(m['eligibility'], 'CAS')
        self.assertEqual(m['recorded_ltp'], 14071.0)
        self.assertTrue(m['mark_time'].startswith('2026-11-23T15:30'))
        self.assertEqual(m['policy'], 'EOD_MARK_V1')

    def test_quote_already_at_auction_print_is_used(self):
        bars = [bar('15:14', 1190.0, 100), bar('15:29', 1201.15, 19707)]
        m = em.resolve(ltp=1201.15, ltt=t('15:29', s=34), bars=bars, eligible=True, session=D, now=AFTER)
        self.assertEqual((m['source'], m['price'], m['basis']), (em.AUCTION_1529, 1201.15, 'quote'))

    def test_auction_print_missing_is_stale_not_a_close(self):
        bars = [bar('15:14', 14071.0, 3109)]
        m = em.resolve(ltp=14071.0, ltt=t('15:14', s=59), bars=bars, eligible=True, session=D, now=AFTER)
        self.assertEqual(m['source'], em.STALE)
        self.assertFalse(m['usable'])
        self.assertEqual(m['price'], 14071.0)          # reference only
        self.assertIn('15:14:59', m['reason'])

    def test_non_auction_liquid_uses_last_trade(self):
        bars = [bar('15:28', 400.0, 900), bar('15:29', 400.05, 1200)]
        m = em.resolve(ltp=400.05, ltt=t('15:29', s=59), bars=bars, eligible=False, session=D, now=AFTER)
        self.assertEqual((m['source'], m['price'], m['eligibility']), (em.LAST_TRADE, 400.05, 'CONTINUOUS'))
        self.assertTrue(m['usable'])

    def test_non_auction_illiquid_last_trade_earlier_in_session(self):
        m = em.resolve(ltp=55.2, ltt=t('14:50', s=3), bars=[bar('14:50', 55.2, 10)], eligible=False, session=D, now=AFTER)
        self.assertEqual((m['source'], m['price']), (em.LAST_TRADE, 55.2))
        self.assertTrue(m['mark_time'].startswith('2026-11-23T14:50:03'))

    def test_later_bar_beats_an_older_quote(self):
        m = em.resolve(ltp=99.0, ltt=t('15:10'), bars=[bar('15:25', 98.5, 40)], eligible=False, session=D, now=AFTER)
        self.assertEqual((m['source'], m['price'], m['basis']), (em.LAST_TRADE, 98.5, '1m bar'))

    def test_unknown_eligibility(self):
        quiet = em.resolve(ltp=14071.0, ltt=t('15:14', s=59), bars=MARUTI_BARS, eligible=None, session=D, now=AFTER)
        self.assertEqual((quiet['source'], quiet['eligibility']), (em.AUCTION_1529, 'UNKNOWN'))
        no_print = em.resolve(ltp=14071.0, ltt=t('15:14', s=59), bars=[bar('15:14', 14071.0, 9)], eligible=None, session=D, now=AFTER)
        self.assertEqual(no_print['source'], em.STALE)
        cont = em.resolve(ltp=10.0, ltt=t('15:22'), bars=[bar('15:22', 10.0, 5)], eligible=None, session=D, now=AFTER)
        self.assertEqual(cont['source'], em.LAST_TRADE)

    def test_not_applied_before_the_session_closes(self):
        self.assertIsNone(em.resolve(ltp=14071.0, ltt=t('15:14', s=59), bars=MARUTI_BARS, eligible=True, session=D, now=t('15:20')))

    def test_no_trade_in_valuation_session_is_stale_and_no_price_is_unknown(self):
        prev = t('15:29', D - timedelta(days=3))
        m = em.resolve(ltp=50.0, ltt=prev, bars=[], eligible=False, session=D, now=AFTER)
        self.assertEqual((m['source'], m['usable'], m['price']), (em.STALE, False, 50.0))
        u = em.resolve(ltp=None, ltt=None, bars=[], eligible=False, session=D, now=AFTER)
        self.assertEqual((u['source'], u['usable'], u['price']), (em.UNKNOWN, False, None))

    def test_unverified_december_schedule_is_never_labelled_auction_1529(self):
        d = date(2026, 12, 8)
        bars = [bar('15:14', 100.0, 5, d), bar('15:29', 101.0, 50, d)]
        m = em.resolve(ltp=100.0, ltt=t('15:14', d), bars=bars, eligible=True, session=d, now=t('16:00', d))
        self.assertNotEqual(m['source'], em.AUCTION_1529)
        self.assertFalse(m['usable'])
        self.assertIn('CAS_UNVERIFIED_SUBPHASE', m['reason'])

    def test_valuation_session(self):
        self.assertEqual(em.valuation_session([t('15:14', s=59), t('15:29', D - timedelta(days=1))], AFTER), D)
        self.assertIsNone(em.valuation_session([None], AFTER))


def core_pos(pid, key, side='long', entry=13916.0, qty=129, ltp=14071.0, ltt=None, state='OPEN', acct='A'):
    return {'id': pid, 'lifecycle_id': pid, 'account': acct, 'state': state, 'side': side, 'symbol': pid,
            'instrument_key': key, 'entry_price': entry, 'quantity': qty, 'ltp': ltp,
            'quote_time': (ltt or t('15:14', s=59)).isoformat(), 'unrealised_pl': (1 if side == 'long' else -1) * (ltp - entry) * qty,
            'estimated_fees': 100.0}


class CoreOverlay(unittest.TestCase):
    def marks(self, positions, elig, bars):
        return em.core_marks(positions, now=AFTER, eligibility=lambda k, d: elig.get(k), bars_for=lambda keys, d: bars)

    def test_account_returns_price_the_auction_mark_and_count_provenance(self):
        ps = [core_pos('M', 'K1')]
        marks = self.marks(ps, {'K1': True}, {'K1': MARUTI_BARS})
        r = account_returns(ps, AFTER, 60, eod_marks=marks)['A']
        self.assertEqual(r['unpriced'], [])
        self.assertAlmostEqual(r['open_gross'], (14010 - 13916) * 129)
        self.assertAlmostEqual(r['open_net'], (14010 - 13916) * 129 - 100)
        self.assertEqual(r['eod_marks'], {'AUCTION_1529': 1})

    def test_short_sign_and_stale_mark_stays_unpriced(self):
        ps = [core_pos('S', 'K2', side='short', entry=500.0, qty=10, ltp=490.0), core_pos('X', 'K3')]
        bars = {'K2': [bar('15:14', 490.0, 5), bar('15:29', 480.0, 500)], 'K3': [bar('15:14', 14071.0, 5)]}
        marks = self.marks(ps, {'K2': True, 'K3': True}, bars)
        r = account_returns(ps, AFTER, 60, eod_marks=marks)['A']
        self.assertEqual(r['unpriced'], ['X'])
        self.assertEqual(r['priced_subset']['net'], round((500 - 480) * 10 - 100, 2))
        self.assertEqual(r['eod_marks'], {'AUCTION_1529': 1, 'STALE': 1})

    def test_without_eod_marks_behaviour_is_unchanged(self):
        ps = [core_pos('M', 'K1')]
        self.assertEqual(account_returns(ps, AFTER, 60), account_returns(ps, AFTER, 60, eod_marks=None))
        self.assertNotIn('eod_marks', account_returns(ps, AFTER, 60)['A'])

    def test_cards_overlay_never_mutates_stored_positions(self):
        ps = [core_pos('M', 'K1')]
        before = copy.deepcopy(ps)
        marks = self.marks(ps, {'K1': True}, {'K1': MARUTI_BARS})
        v = {'active': [{'lifecycle_id': 'M', 'state': 'ACTIVE', 'side': 'long', 'entry_price': 13916.0, 'quantity': 129,
                         'ltp': 14071.0, 'quote_time': ps[0]['quote_time'], 'pl': 19995.0, 'pl_kind': 'UNREALISED',
                         'warnings': ['quote stale (> 60s): P/L not current', 'other']}],
             'protection': [], 'history': [{'lifecycle_id': 'M', 'state': 'EXITED', 'ltp': 1.0}]}
        em.overlay_cards(v, marks)
        c = v['active'][0]
        self.assertEqual((c['ltp'], c['pl'], c['ltp_recorded']), (14010.0, (14010 - 13916) * 129, 14071.0))
        self.assertEqual(c['mark']['source'], em.AUCTION_1529)
        self.assertEqual(c['warnings'], ['other'])
        self.assertTrue(c['valuation_time'].startswith('2026-11-23T15:30'))
        self.assertEqual(v['history'][0], {'lifecycle_id': 'M', 'state': 'EXITED', 'ltp': 1.0})
        self.assertEqual(ps, before)

    def test_stale_card_keeps_price_and_says_why(self):
        ps = [core_pos('M', 'K1')]
        marks = self.marks(ps, {'K1': True}, {'K1': [bar('15:14', 14071.0, 9)]})
        v = {'active': [{'lifecycle_id': 'M', 'state': 'ACTIVE', 'side': 'long', 'ltp': 14071.0, 'pl': 1.0, 'warnings': []}], 'protection': []}
        em.overlay_cards(v, marks)
        c = v['active'][0]
        self.assertEqual((c['ltp'], c['pl']), (14071.0, 1.0))
        self.assertTrue(any(w.startswith('EOD mark STALE') for w in c['warnings']))

    def test_in_session_no_marks(self):
        ps = [core_pos('M', 'K1', ltt=t('15:10'))]
        marks = em.core_marks(ps, now=t('15:12'), eligibility=lambda k, d: True, bars_for=lambda keys, d: {'K1': MARUTI_BARS})
        self.assertEqual(marks, {})


class MastOverlay(unittest.TestCase):
    def test_rows_and_ledger_total(self):
        rows = [{'id': 'a', 'symbol': 'MARUTI', 'side': 'long', 'state': 'OPEN', 'entry_price': 13900.0, 'quantity': 10,
                 'ltp': 14071.0, 'last_mark_time': t('15:14', s=59).isoformat(), 'unrealised_pnl': 1710.0,
                 'since_entry_pct': round(100 * (14071 / 13900 - 1), 4), 'daily_mtm_pct': round(100 * (14071 / 14000 - 1), 4)},
                {'id': 'b', 'symbol': 'EXIDEIND', 'side': 'long', 'state': 'OPEN', 'entry_price': 390.0, 'quantity': 100,
                 'ltp': 400.05, 'last_mark_time': t('15:29', s=59).isoformat(), 'unrealised_pnl': 1005.0,
                 'since_entry_pct': 2.5769, 'daily_mtm_pct': 0.1},
                {'id': 'c', 'symbol': 'ITC', 'side': 'short', 'state': 'EXITED', 'ltp': 301.0, 'last_mark_time': None}]
        v = {'ledger': {'positions': rows, 'unrealised_pnl': 2715.0}}
        keys = {'MARUTI': 'K1', 'EXIDEIND': 'K2', 'ITC': 'K3'}
        bars = {'K1': MARUTI_BARS, 'K2': [bar('15:29', 400.05, 300)]}
        em.overlay_mast_view(v, now=AFTER, key_of=keys.get, eligibility=lambda k, d: {'K1': True, 'K2': False}.get(k),
                             bars_for=lambda ks, d: bars)
        a, b, c = v['ledger']['positions']
        self.assertEqual((a['ltp'], a['ltp_recorded'], a['eod_mark']['source']), (14010.0, 14071.0, em.AUCTION_1529))
        self.assertAlmostEqual(a['unrealised_pnl'], 1100.0)
        self.assertAlmostEqual(a['since_entry_pct'], round(100 * (14010 / 13900 - 1), 4))
        self.assertAlmostEqual(a['daily_mtm_pct'], round(100 * (14010 / 14000 - 1), 4), 3)
        self.assertEqual((b['ltp'], b['eod_mark']['source']), (400.05, em.LAST_TRADE))
        self.assertNotIn('eod_mark', c)
        s = v['ledger']['eod_marks']
        self.assertEqual(s['counts'], {'AUCTION_1529': 1, 'LAST_TRADE': 1})
        self.assertAlmostEqual(s['adjustment_inr'], -610.0)
        self.assertAlmostEqual(v['ledger']['unrealised_pnl'], 2105.0)


class ReadOnlySources(unittest.TestCase):
    def test_frozen_eligibility_reads_only_the_frozen_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(em.frozen_eligibility(tmp, D))
            self.assertEqual(list(Path(tmp).iterdir()), [])          # never builds or writes a snapshot
            (Path(tmp) / 'session_eligibility').mkdir()
            (Path(tmp) / 'session_eligibility' / '2026-11-23.json').write_text(json.dumps(
                {'as_of': '2026-11-23', 'source': 's', 'sha256': 'x', 'keys': ['K1']}))
            e = em.frozen_eligibility(tmp, D)
            self.assertEqual((e('K1', D), e('K2', D), e('K1', date(2026, 11, 24))), (True, False, None))

    def test_read_bars_is_read_only_and_session_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'l.sqlite3'
            self.assertEqual(em.read_bars(db, ['K1'], D), {})
            self.assertFalse(db.exists())                              # missing ledger is never created
            c = sqlite3.connect(db)
            c.execute('CREATE TABLE candles_1m (instrument_key TEXT, start_ist TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT,'
                      ' PRIMARY KEY (instrument_key, start_ist)) WITHOUT ROWID')
            rows = [('K1', t('15:29').isoformat(), 1, 1, 1, 14010.0, 29392, 'feed_i1'),
                    ('K1', t('15:20').isoformat(), 1, 1, 1, 14071.0, 0, 'feed_i1'),
                    ('K1', t('15:29', D - timedelta(days=1)).isoformat(), 1, 1, 1, 1.0, 9, 'feed_i1'),
                    ('K2', t('15:29').isoformat(), 1, 1, 1, 5.0, 9, 'feed_i1')]
            c.executemany('INSERT INTO candles_1m VALUES (?,?,?,?,?,?,?,?)', rows)
            c.commit(); c.close()
            got = em.read_bars(db, ['K1'], D)
            self.assertEqual(list(got), ['K1'])
            self.assertEqual([(b[0].strftime('%H:%M'), b[1], b[2]) for b in got['K1']], [('15:20', 14071.0, 0), ('15:29', 14010.0, 29392)])


class Identity(unittest.TestCase):
    def test_core_v1_1_identity_unchanged_and_module_outside_it(self):
        from qtn.core_runtime import CORE_MODULES, files_hash
        from qtn.core_sized import V1_1_IMPLEMENTATION
        self.assertEqual(files_hash(CORE_MODULES), V1_1_IMPLEMENTATION)
        self.assertNotIn('eod_mark.py', CORE_MODULES)
        self.assertNotIn('core_accounting.py', CORE_MODULES)

    def test_frozen_exit_sprint_config_unchanged(self):
        import sys
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root / 'tools'))
        import exit_sprint
        cfg, h = exit_sprint.load_config()
        self.assertEqual((h, exit_sprint.config_hash(cfg)), ('baacd3b0b5c26607', 'baacd3b0b5c26607'))

    def test_module_has_no_write_or_order_paths(self):
        src = (Path(__file__).resolve().parents[1] / 'qtn' / 'eod_mark.py').read_text()
        for bad in ('INSERT', 'UPDATE ', 'DELETE', 'place_order', 'requests.', 'urlopen', '.write_text('):
            self.assertNotIn(bad, src)


if __name__ == '__main__':
    unittest.main()
