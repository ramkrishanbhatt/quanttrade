"""LEARN_V1 (tools/learn.py): read-only post-close pattern learning. Dual-half split, cost deduction, LOW_SAMPLE,
HOLDS_BOTH_HALVES, expanding windows, out-of-sample gate progress, and read-only safety of every source."""
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import learn as L  # noqa: E402
from qtn.timeutil import IST  # noqa: E402


def tr(session, gross, cost=0.16, **kw):
    d = dict(universe='native_short', session=session, gross=gross, cost=cost, net=gross - cost, mfe=1.0, mae=-0.5)
    d.update(kw)
    return d


S = ['2026-11-%02d' % d for d in (2, 3, 4, 5, 6, 9)]


class Stats(unittest.TestCase):
    def test_cost_deduction_and_win_is_net_positive(self):
        s = L.stats([tr(S[0], 0.10), tr(S[0], 0.30), tr(S[0], 1.0, cost=0.59)])
        self.assertEqual(s['n'], 3)
        self.assertAlmostEqual(s['gross'], (0.10 + 0.30 + 1.0) / 3, 4)
        self.assertAlmostEqual(s['net'], ((0.10 - 0.16) + (0.30 - 0.16) + (1.0 - 0.59)) / 3, 4)
        self.assertAlmostEqual(s['win_pct'], 200 / 3, 1)        # 0.10 gross is a net loser
        self.assertEqual((s['mfe'], s['mae']), (1.0, -0.5))

    def test_empty_stats(self):
        self.assertEqual(L.stats([])['n'], 0)
        self.assertIsNone(L.stats([])['net'])

    def test_core_costs_by_arm(self):
        self.assertEqual(L.COSTS['delivery_long'], 0.59)
        self.assertEqual(L.COSTS['intraday_long'], L.COSTS['intraday_short'], 0.16)


class Halves(unittest.TestCase):
    def test_split_by_sessions(self):
        early, late = L.split_sessions(S)
        self.assertEqual((early, late), (S[:3], S[3:]))
        e, l = L.split_sessions(S[:5])                         # odd: early gets the smaller half
        self.assertEqual((len(e), len(l)), (2, 3))

    def _trades(self, pass_good_early, pass_good_late, n=40):
        out = []
        for i, s in enumerate(S):
            good = pass_good_early if s in S[:3] else pass_good_late
            for k in range(n):
                out.append(tr(s, 0.6 if good else -0.4, flag=True))
                out.append(tr(s, 0.0, flag=False))
        return out

    def test_holds_both_halves(self):
        f = {'id': 'F', 'universe': 'native_short', 'label': 'x', 'pred': lambda t: t['flag']}
        r = L.evaluate_filter(f, self._trades(True, True), freeze='2026-11-30')
        self.assertEqual(r['status'], 'HOLDS_BOTH_HALVES')
        self.assertNotIn('LOW_SAMPLE', r['flags'])
        self.assertGreater(r['early']['delta'], 0)
        self.assertGreater(r['late']['delta'], 0)

    def test_fails_one_half(self):
        f = {'id': 'F', 'universe': 'native_short', 'label': 'x', 'pred': lambda t: t['flag']}
        self.assertEqual(L.evaluate_filter(f, self._trades(True, False), freeze='2026-11-30')['status'], 'FAILS_ONE_HALF')
        self.assertEqual(L.evaluate_filter(f, self._trades(False, False), freeze='2026-11-30')['status'], 'FAILS_BOTH_HALVES')

    def test_low_sample_flag(self):
        f = {'id': 'F', 'universe': 'native_short', 'label': 'x', 'pred': lambda t: t['flag']}
        r = L.evaluate_filter(f, self._trades(True, True, n=5), freeze='2026-11-30')
        self.assertEqual(r['status'], 'HOLDS_BOTH_HALVES')
        self.assertIn('LOW_SAMPLE', r['flags'])

    def test_split_sensitive_flag(self):
        f = {'id': 'F', 'universe': 'native_short', 'label': 'x', 'pred': lambda t: t['flag']}
        good = L.evaluate_filter(f, self._trades(True, True), freeze='2026-11-30', study_split=S[1])
        self.assertEqual((good['status'], good['study_split']['holds'], good['flags']), ('HOLDS_BOTH_HALVES', True, []))
        # first session bad for passing trades: the median early half (S0-S2) still holds, a cut at S[1] (early = S0) fails
        ts = [dict(x, gross=-0.4, net=-0.56) if x['session'] == S[0] and x['flag'] else x for x in self._trades(True, True)]
        r = L.evaluate_filter(f, ts, freeze='2026-11-30', study_split=S[1])
        self.assertEqual((r['status'], r['study_split']['holds']), ('HOLDS_BOTH_HALVES', False))
        self.assertIn('SPLIT_SENSITIVE', r['flags'])
        self.assertNotIn('study_split', L.evaluate_filter(f, ts, freeze='2026-11-30', study_split=None))

    def test_insufficient_when_a_half_has_no_pass_trades(self):
        f = {'id': 'F', 'universe': 'native_short', 'label': 'x', 'pred': lambda t: t['flag'] and t['session'] in S[3:]}
        self.assertEqual(L.evaluate_filter(f, self._trades(True, True), freeze='2026-11-30')['status'], 'INSUFFICIENT')

    def test_unevaluable_trades_are_excluded_from_both_sides(self):
        ts = self._trades(True, True) + [tr(S[0], -9.0, flag=None)] * 50
        f = {'id': 'F', 'universe': 'native_short', 'label': 'x', 'pred': lambda t: t['flag']}
        r = L.evaluate_filter(f, ts, freeze='2026-11-30')
        self.assertEqual(r['unevaluable'], 50)
        self.assertEqual(r['status'], 'HOLDS_BOTH_HALVES')

    def test_expanding_window_and_forward(self):
        f = {'id': 'F', 'universe': 'native_short', 'label': 'x', 'pred': lambda t: t['flag']}
        r = L.evaluate_filter(f, self._trades(True, True), freeze=S[3])
        self.assertEqual([p['session'] for p in r['expanding']], S)
        self.assertTrue(all(p['delta'] > 0 for p in r['expanding']))
        self.assertEqual((r['forward']['sessions'], r['forward']['pass']['n']), (2, 80))


class Gates(unittest.TestCase):
    def test_gate_progress_and_down_week_proxy(self):
        sessions = ['2026-11-24', '2026-11-25', '2026-11-30']
        g = L.gate_progress(sessions, freeze='2026-11-23', day_close={'2026-11-24': -0.5, '2026-11-25': 0.2, '2026-11-30': 0.4})
        self.assertEqual(g['forward_sessions'], 3)
        self.assertEqual((g['review_10']['done'], g['review_10']['remaining']), (3, 7))
        self.assertEqual(g['walk_forward_18']['remaining'], 15)
        self.assertEqual(g['down_week_proxy'], {'2026-W48': -0.3, '2026-W49': 0.4})
        self.assertTrue(g['has_down_week_proxy'])

    def test_through_default_is_latest_closed_session(self):
        self.assertEqual(L.default_through(datetime(2026, 11, 24, 15, 40, tzinfo=IST)), '2026-11-24')
        self.assertEqual(L.default_through(datetime(2026, 11, 24, 12, 0, tzinfo=IST)), '2026-11-23')


# ------------------------------------------------------------------ end-to-end on fixture ledgers (read-only safety)

def build_fixtures(d: Path):
    (d / 'core').mkdir(parents=True)
    n = sqlite3.connect(d / 'quanttrade_next.sqlite3')
    n.execute('CREATE TABLE positions (id TEXT PRIMARY KEY, strategy TEXT, session_date TEXT, symbol TEXT, side TEXT, '
              'rules_version TEXT, state TEXT, payload_json TEXT, updated_utc TEXT)')
    n.execute('CREATE TABLE candles_1m (instrument_key TEXT, start_ist TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, '
              'source TEXT, PRIMARY KEY (instrument_key, start_ist)) WITHOUT ROWID')
    i = 0
    for k, s in enumerate(S):
        day = date.fromisoformat(s)
        for key in ('A', 'B', 'C'):
            for m, px in ((0, 100.0), (60, 99.0 if k % 2 else 101.0)):
                t = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST) + timedelta(minutes=m)
                n.execute('INSERT INTO candles_1m VALUES (?,?,?,?,?,?,?,?)', (key, t.isoformat(), 100.0, 101, 99, px, 10, 'x'))
        for side, strat in (('short', 'native_v1_0_1_sym'), ('long', 'native_v1_shadow')):
            for j in range(4):
                i += 1
                snap = {'ltp': 99.0, 'd_vwap': 100.0, 'd_close': 99.0, 'd_ema20': 100.0 if j % 2 else 98.0,
                        'pct_change': -1.0 if side == 'short' else 1.0, 'm5_vol': 300, 'm5_vol_sma20': 100}
                p = {'booked_pct': 0.5 if j % 2 else -0.2, 'entry_time': '%sT10:%02d:00+05:30' % (s, 20 + j),
                     'mfe_pct': 0.8, 'mae_pct': -0.3, 'entry_snapshot': snap,
                     'entry_assessment': {'optional_passed': 3 if j % 2 else 2, 'score': 100 if j % 2 else 80}}
                n.execute('INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?)',
                          ('p%d' % i, strat, s, 'S%d' % j, side, 'v', 'EXITED', json.dumps(p), 'u'))
    n.execute("INSERT INTO positions VALUES ('open1','native_v1_shadow',?,'X','long','v','OPEN','{}','u')", (S[-1],))
    n.commit(); n.close()
    c = sqlite3.connect(d / 'core' / 'core_paper.sqlite3')
    c.execute('CREATE TABLE core_positions (id TEXT PRIMARY KEY, account TEXT, state TEXT, payload TEXT NOT NULL)')
    for k, s in enumerate(S):
        for arm, side in (('intraday_long', 'long'), ('intraday_short', 'short'), ('delivery_long', 'long')):
            p = {'arm': arm, 'side': side, 'method': 'score', 'entry_session': s, 'entry_time': '%sT10:30:00+05:30' % s,
                 'entry_price': 100.0, 'exit_price': 101.0, 'mfe_pct': 1.2, 'mae_pct': -0.4, 'exit_reason': 'X'}
            c.execute('INSERT INTO core_positions VALUES (?,?,?,?)', ('%s%s' % (arm, s), 'a', 'EXITED', json.dumps(p)))
    c.commit(); c.close()


def digest(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class EndToEnd(unittest.TestCase):
    def test_run_is_read_only_and_writes_only_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            build_fixtures(d)
            srcs = [d / 'quanttrade_next.sqlite3', d / 'core' / 'core_paper.sqlite3']
            before = {p: digest(p) for p in srcs}
            files_before = {p for p in d.rglob('*') if p.is_file()}
            out = L.run(data_dir=d, through=S[-1], now=datetime(2026, 11, 9, 18, 0, tzinfo=IST), min_market_names=2)
            self.assertEqual({p: digest(p) for p in srcs}, before)
            new = {p for p in d.rglob('*') if p.is_file()} - files_before
            self.assertTrue(new)
            self.assertTrue(all(str(p).startswith(str(d / 'reports' / 'learn')) for p in new), new)
            doc = json.loads((out / 'summary.json').read_text())
            self.assertEqual(doc['through'], S[-1])
            self.assertEqual(doc['policy'], 'LEARN_V1_1')   # LEARN_V1 sections unchanged (test_index_signal golden)
            ids = {f['id'] for f in doc['filters']}
            self.assertTrue({'SHORT_DAILY_BELOW_EMA20', 'SHORT_ALL_3_OPTIONAL', 'SHORT_VWAP_0_75_1_5'} <= ids)
            self.assertTrue({'CORE_INTRADAY_SHORT', 'CORE_INTRADAY_LONG', 'CORE_DELIVERY_LONG'} <= set(doc['core_arms']))
            self.assertAlmostEqual(doc['core_arms']['CORE_DELIVERY_LONG']['all']['net'], 1.0 - 0.59, 3)
            self.assertIn('regime', doc['long_context'])
            self.assertEqual(doc['universes']['native_long']['trades'], 24)      # OPEN row excluded
            md = (out / 'summary.md').read_text()
            for s in ('HOLDS_BOTH_HALVES', 'LOW_SAMPLE', '10-session', '18-session', 'not a proven quality signal'):
                self.assertIn(s, md)

    def test_through_date_excludes_later_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            build_fixtures(d)
            out = L.run(data_dir=d, through=S[2], now=datetime(2026, 11, 9, 18, 0, tzinfo=IST), min_market_names=2)
            doc = json.loads((out / 'summary.json').read_text())
            self.assertEqual(doc['universes']['native_short']['sessions'], 3)

    def test_source_has_no_write_paths_to_sources_and_identity_unchanged(self):
        src = (ROOT / 'tools' / 'learn.py').read_text()
        for bad in ('INSERT', 'UPDATE ', 'DELETE', 'place_order', 'urlopen', 'requests.'):
            self.assertNotIn(bad, src)
        self.assertIn('mode=ro', src)
        from qtn.core_runtime import CORE_MODULES, files_hash
        from qtn.core_sized import V1_1_IMPLEMENTATION
        self.assertEqual(files_hash(CORE_MODULES), V1_1_IMPLEMENTATION)
        sys.path.insert(0, str(ROOT / 'tools'))
        import exit_sprint
        self.assertEqual(exit_sprint.load_config()[1], 'baacd3b0b5c26607')


if __name__ == '__main__':
    unittest.main()
