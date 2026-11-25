"""INDEX-SIGNAL-V1 (25 Nov 2026): index 1m bars captured behind QTN_INDEX_BARS (OFF by default), an offline-capable
index backfill into its own SQLite file, and LEARN_V1_1 index market-signal filters beside the median-stock proxy.

Covers: flag OFF = zero index writes and an unchanged subscription list; flag ON = index bars persisted with
source 'index_feed' and the trading paths (stock bars, regime, index_hist) unchanged; the backfill writes only its own
DB, is idempotent, works offline from its cache and never prints a token; learn's existing LEARN_V1 output stays
byte-identical, index filters are unevaluable (never guessed) where index data is missing; identity hashes unchanged."""
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qtn.timeutil import IST  # noqa: E402

NOW = datetime(2026, 11, 19, 11, 0, tzinfo=IST)
NIFTY, BANK, N500 = 'NSE_INDEX|Nifty 50', 'NSE_INDEX|Nifty Bank', 'NSE_INDEX|Nifty 500'


def _desk(env):
    from qtn.desk import Desk
    from qtn.config import Config
    from qtn.ledger import Ledger
    from tests.test_engine import MAIN, D
    from tests.test_review_p1 import known_fields
    e = {'HOME': '/tmp'}
    e.update(env)
    led = Ledger(':memory:')
    dk = Desk(Config(e), led, [{'symbol': 'AAA', 'instrument_key': 'NSE_EQ|A'}], [MAIN], D, 'fixture', known_fields())
    return dk, led


def _feed(dk, day):
    """Two minutes of quotes for NIFTY, BANK NIFTY, a sector, NIFTY 500 and one stock (ticks + exchange i1 bars)."""
    t0 = datetime(day.year, day.month, day.day, 9, 15, 10, tzinfo=IST)
    for m in range(3):
        t = t0 + timedelta(minutes=m)
        for key, px in ((NIFTY, 24000.0 + m), (BANK, 52000.0 - m), ('NSE_INDEX|Nifty IT', 40000.0 + m), (N500, 22000.0 + m)):
            dk.on_quote({'key': key, 'ltp': px, 'cp': 23900.0, 'ltt': t, 'recv': t,
                         'i1': [{'start': t.replace(second=0) - timedelta(minutes=1), 'open': px - 1, 'high': px + 2,
                                 'low': px - 3, 'close': px, 'vol': 0}] if m else []})
        dk.on_quote({'key': 'NSE_EQ|A', 'ltp': 100.0 + m, 'cp': 99.0, 'ltt': t, 'recv': t, 'vtt': 1000 * (m + 1), 'i1': []})
    return t0.replace(second=0) + timedelta(minutes=3)


def _rows(led):
    return [tuple(r) for r in led.db.execute('SELECT instrument_key, start_ist, o, h, l, c, v, source FROM candles_1m '
                                             'ORDER BY instrument_key, start_ist')]


class IndexBarsFlag(unittest.TestCase):
    def test_config_default_off_and_strict_values(self):
        from qtn.config import Config, ConfigError
        self.assertFalse(Config({'HOME': '/tmp'}).index_bars_enabled)
        self.assertTrue(Config({'HOME': '/tmp', 'QTN_INDEX_BARS': '1'}).index_bars_enabled)
        with self.assertRaises(ConfigError):
            Config({'HOME': '/tmp', 'QTN_INDEX_BARS': 'yes'})

    def test_flag_off_writes_no_index_rows_and_builds_no_index_bars(self):
        from qtn.desk import Desk  # noqa: F401
        from tests.test_engine import D
        dk, led = _desk({})
        self.assertIsNone(dk.index_bars)
        B = _feed(dk, D)
        dk._persist_candles(B)
        keys = {r[0] for r in _rows(led)}
        self.assertEqual(keys, {'NSE_EQ|A'})
        self.assertFalse(any(k.startswith('NSE_INDEX') for k in keys))

    def test_flag_on_persists_index_bars_with_distinct_source_and_trading_paths_unchanged(self):
        from tests.test_engine import D
        off, led_off = _desk({})
        on, led_on = _desk({'QTN_INDEX_BARS': '1'})
        B = _feed(off, D)
        _feed(on, D)
        off._persist_candles(B)
        on._persist_candles(B)
        rows_on = _rows(led_on)
        idx = [r for r in rows_on if r[0].startswith('NSE_INDEX')]
        self.assertTrue(idx)
        self.assertEqual({r[7] for r in idx}, {'index_feed'})
        self.assertEqual({r[0] for r in idx}, {NIFTY, BANK, 'NSE_INDEX|Nifty IT', N500})
        self.assertTrue(all(r[6] == 0 for r in idx))                     # indices carry no traded volume
        # stock rows, regime evidence and index quote history are identical with the flag ON and OFF
        self.assertEqual([r for r in rows_on if not r[0].startswith('NSE_INDEX')], _rows(led_off))
        self.assertEqual(on.regime(B), off.regime(B))
        self.assertEqual({k: list(v) for k, v in on.index_hist.items()}, {k: list(v) for k, v in off.index_hist.items()})
        self.assertEqual(set(on.index_quotes), set(off.index_quotes))
        self.assertNotIn(N500, on.index_quotes)                           # capture-only key: bars, not display/regime
        self.assertNotIn(N500, on.extra_quotes)
        # exchange i1 bar supersedes the tick-built bar for the same minute
        n915 = [r for r in idx if r[0] == NIFTY and r[1].startswith(str(D) + 'T09:15')][0]
        self.assertEqual((n915[2], n915[3], n915[4], n915[5]), (24000.0, 24003.0, 23998.0, 24001.0))   # i1, not the 24000 tick bar
        # persisted once (bounded writes): a second call writes nothing new
        before = len(rows_on)
        on._persist_candles(B)
        self.assertEqual(len(_rows(led_on)), before)

    def test_subscription_adds_capture_indices_only_when_flag_on(self):
        from qtn.config import Config
        from qtn.desk import CAPTURE_INDICES, BENCHMARKS, SECTOR_INDICES, subscription_index_keys
        off = subscription_index_keys(Config({'HOME': '/tmp'}))
        self.assertEqual(off, list(BENCHMARKS) + list(SECTOR_INDICES))       # unchanged list, unchanged order
        on = subscription_index_keys(Config({'HOME': '/tmp', 'QTN_INDEX_BARS': '1'}))
        self.assertEqual(on, off + list(CAPTURE_INDICES))
        self.assertIn(N500, CAPTURE_INDICES)
        self.assertFalse(set(CAPTURE_INDICES) & (set(BENCHMARKS) | set(SECTOR_INDICES)))
        import inspect
        from qtn import app
        self.assertIn('subscription_index_keys(self.cfg)', inspect.getsource(app))

    def test_capture_keys_are_real_upstox_index_keys(self):
        from qtn.desk import CAPTURE_INDICES
        p = next((c for c in (ROOT / 'data' / 'instruments_NSE.json',
                              ROOT.parents[1] / 'quanttrade_next' / 'data' / 'instruments_NSE.json') if c.exists()), None)
        if p is None:
            self.skipTest('instrument master not present in this checkout')
        keys = {r['instrument_key'] for r in json.loads(p.read_text()) if r.get('segment') == 'NSE_INDEX'}
        self.assertEqual(set(CAPTURE_INDICES) - keys, set())


# ------------------------------------------------------------------ backfill

def _ledger(d, sessions):
    d.mkdir(parents=True, exist_ok=True)
    n = sqlite3.connect(d / 'quanttrade_next.sqlite3')
    n.execute('CREATE TABLE positions (id TEXT PRIMARY KEY, strategy TEXT, session_date TEXT, symbol TEXT, side TEXT, '
              'rules_version TEXT, state TEXT, payload_json TEXT, updated_utc TEXT)')
    n.execute('CREATE TABLE candles_1m (instrument_key TEXT, start_ist TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, '
              'source TEXT, PRIMARY KEY (instrument_key, start_ist)) WITHOUT ROWID')
    for i, s in enumerate(sessions):
        n.execute("INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?)", ('p%d' % i, 'x', s, 'S', 'long', 'v', 'EXITED', '{}', 'u'))
    n.commit()
    n.close()


def _candles(key, day_from, day_to, unit):
    out = []
    d = date.fromisoformat(day_from)
    while d <= date.fromisoformat(day_to):
        if d.weekday() < 5:
            if unit == 'days':
                out.append(['%sT00:00:00+05:30' % d, 100.0, 101.0, 99.0, 100.5, 0, 0])
            else:
                for m in range(0, 375, 60):
                    t = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST) + timedelta(minutes=m)
                    out.append([t.isoformat(), 100.0, 101.0, 99.0, 100.0 + m / 100, 0, 0])
        d += timedelta(days=1)
    return list(reversed(out))                                      # Upstox returns newest first


class FakeClient:
    TOKEN = 'SECRET-TOKEN-abc123'

    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def historical_candles(self, key, unit, interval, to_date, from_date=None):
        self.calls.append(('hist', key, unit, interval, to_date, from_date))
        if self.fail:
            from qtn.upstox import UpstoxError
            raise UpstoxError(500, 'boom Bearer %s' % self.TOKEN)
        return _candles(key, from_date, to_date, unit)

    def intraday_candles(self, key, unit='minutes', interval=1):
        self.calls.append(('intra', key, unit, interval))
        return []

    def access_token(self):
        return self.TOKEN


def _digest(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class Backfill(unittest.TestCase):
    SESS = ['2026-10-21', '2026-10-30', '2026-11-03', '2026-11-20']
    NOW = datetime(2026, 11, 25, 18, 0, tzinfo=IST)

    def _run(self, d, client, **kw):
        from tools import index_backfill as IB
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rep = IB.run(data_dir=d, client=client, now=self.NOW, **kw)
        return rep, out.getvalue() + err.getvalue()

    def test_writes_only_its_own_db_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _ledger(d, self.SESS)
            led = d / 'quanttrade_next.sqlite3'
            before = _digest(led)
            files_before = {p for p in d.rglob('*') if p.is_file()}
            c = FakeClient()
            rep, _ = self._run(d, c)
            self.assertEqual(_digest(led), before)
            new = {p for p in d.rglob('*') if p.is_file()} - files_before
            self.assertTrue(new)
            self.assertTrue(all(str(p).startswith(str(d / 'index_bars')) for p in new), new)
            db = d / 'index_bars' / 'index_bars.sqlite3'
            con = sqlite3.connect(db)
            rows1 = con.execute('SELECT * FROM index_bars_1m ORDER BY 1, 2').fetchall()
            days1 = con.execute('SELECT * FROM index_bars_day ORDER BY 1, 2').fetchall()
            con.close()
            self.assertTrue(rows1 and days1)
            keys = {r[0] for r in rows1}
            self.assertTrue({NIFTY, BANK, N500} <= keys)
            sess = {r[1][:10] for r in rows1}
            self.assertEqual(sess, set(self.SESS))                 # only ledger sessions are stored
            self.assertTrue(all(r[1][10:].startswith('T') and r[1].endswith('+05:30') for r in rows1))
            self.assertEqual(rep['sessions'], self.SESS)
            # second online run: identical bar rows; the complete past month (Oct) comes from the cache; only the
            # still-open current month (Nov, through yesterday) is asked again
            n_calls = len(c.calls)
            self._run(d, c)
            again = c.calls[n_calls:]
            self.assertTrue(again)
            self.assertTrue(all(x[0] == 'hist' and x[5] == '2026-11-01' for x in again), again)
            con = sqlite3.connect(db)
            self.assertEqual(con.execute('SELECT * FROM index_bars_1m ORDER BY 1, 2').fetchall(), rows1)
            con.close()
            self.assertEqual(_digest(led), before)

    def test_month_windows_respect_api_range_and_skip_today(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _ledger(d, self.SESS + ['2026-11-25'])
            c = FakeClient()
            rep, _ = self._run(d, c)
            for call in c.calls:
                if call[0] == 'hist' and call[2] == 'minutes':
                    span = date.fromisoformat(call[4]) - date.fromisoformat(call[5])
                    self.assertLessEqual(span.days, 31)
                    self.assertLess(call[4], '2026-11-25')          # historical API never asked for today
            self.assertIn('2026-11-25', rep['incomplete_sessions'])

    def test_offline_uses_cache_and_makes_no_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _ledger(d, self.SESS)
            self._run(d, FakeClient())
            db = d / 'index_bars' / 'index_bars.sqlite3'
            db.unlink()
            rep, _ = self._run(d, None, offline=True)
            con = sqlite3.connect(db)
            self.assertGreater(con.execute('SELECT count(*) FROM index_bars_1m').fetchone()[0], 0)
            con.close()
            self.assertEqual(rep['mode'], 'offline')

    def test_offline_without_cache_reports_missing_and_never_guesses(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _ledger(d, self.SESS)
            rep, _ = self._run(d, None, offline=True)
            self.assertTrue(rep['missing'])
            con = sqlite3.connect(d / 'index_bars' / 'index_bars.sqlite3')
            self.assertEqual(con.execute('SELECT count(*) FROM index_bars_1m').fetchone()[0], 0)
            con.close()

    def test_errors_never_print_the_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _ledger(d, self.SESS)
            rep, out = self._run(d, FakeClient(fail=True))
            self.assertNotIn(FakeClient.TOKEN, out)
            self.assertNotIn(FakeClient.TOKEN, json.dumps(rep))
            self.assertTrue(rep['errors'])

    def test_source_is_read_only_for_trading_tables(self):
        src = (ROOT / 'tools' / 'index_backfill.py').read_text()
        self.assertIn('mode=ro', src)
        for bad in ('INTO candles_1m', 'INTO positions', 'place_order', 'save_candles'):
            self.assertNotIn(bad, src)


# ------------------------------------------------------------------ learn LEARN_V1_1

def _index_db(d, sessions, nifty_up, bank_up=None, n500_up=None, skip=()):
    p = d / 'index_bars'
    p.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p / 'index_bars.sqlite3')
    con.execute('CREATE TABLE IF NOT EXISTS index_bars_1m (instrument_key TEXT, start_ist TEXT, o REAL, h REAL, l REAL, '
                'c REAL, v INT, oi INT, source TEXT, PRIMARY KEY (instrument_key, start_ist)) WITHOUT ROWID')
    for k, s in enumerate(sessions):
        if s in skip:
            continue
        day = date.fromisoformat(s)
        for key, up in ((NIFTY, nifty_up), (BANK, bank_up if bank_up is not None else nifty_up),
                        (N500, n500_up if n500_up is not None else nifty_up)):
            for m in range(0, 375):
                t = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST) + timedelta(minutes=m)
                px = 100.0 + (0.01 * m if up(k) else -0.01 * m)
                con.execute('INSERT OR REPLACE INTO index_bars_1m VALUES (?,?,?,?,?,?,?,?,?)',
                            (key, t.isoformat(), 100.0 if m == 0 else px, px, px, px, 0, 0, 'upstox_historical'))
    con.commit()
    con.close()


class Learn(unittest.TestCase):
    def setUp(self):
        from tools import learn as L
        from tests.test_learn import build_fixtures, S
        self.L, self.build, self.S = L, build_fixtures, S

    def _run(self, d):
        return json.loads((self.L.run(data_dir=d, through=self.S[-1], now=datetime(2026, 11, 9, 18, 0, tzinfo=IST),
                                      min_market_names=2) / 'summary.json').read_text())

    def test_policy_bumped_and_existing_output_byte_identical_to_learn_v1(self):
        golden = json.loads((ROOT / 'tests' / 'fixtures' / 'learn_v1_golden.json').read_text())
        for with_index in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                self.build(d)
                if with_index:
                    _index_db(d, self.S, lambda k: k % 2 == 0)
                doc = self._run(d)
                self.assertEqual(doc['policy'], 'LEARN_V1_1')
                got = json.loads(json.dumps({k: doc[k] for k in golden}, sort_keys=True))
                self.assertEqual(json.dumps(got, indent=1, sort_keys=True), json.dumps(golden, indent=1, sort_keys=True))

    def test_index_filters_registered_with_their_own_freeze(self):
        ids = {f['id'] for f in self.L.INDEX_FILTERS}
        self.assertTrue({'LONG_NIFTY_UP_AT_ENTRY', 'LONG_BANKNIFTY_UP_AT_ENTRY', 'SHORT_NIFTY_DOWN_AT_ENTRY',
                         'CORE_IL_NIFTY_WITH', 'CORE_IS_NIFTY_WITH', 'CORE_DL_NIFTY_WITH',
                         'LONG_NIFTY_MEDIAN_AGREE_UP', 'SHORT_NIFTY_MEDIAN_AGREE_DOWN'} <= ids)
        self.assertFalse(ids & {f['id'] for f in self.L.FILTERS})
        self.assertGreater(self.L.INDEX_FREEZE, self.L.FREEZE)
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.build(d)
            _index_db(d, self.S, lambda k: k % 2 == 0)
            doc = self._run(d)
            self.assertEqual({f['id'] for f in doc['index_filters']}, ids)
            self.assertTrue(all(f['forward']['since'] == self.L.INDEX_FREEZE for f in doc['index_filters']))
            self.assertEqual(doc['index_gates']['freeze'], self.L.INDEX_FREEZE)
            md = (Path(tmp) / 'reports' / 'learn' / self.S[-1] / 'summary.md').read_text()
            self.assertIn('LEARN_V1_1', md)
            self.assertIn('LONG_NIFTY_UP_AT_ENTRY', md)

    def test_index_signal_values_and_direction(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.build(d)
            _index_db(d, self.S, lambda k: k % 2 == 0)              # NIFTY up on even sessions
            doc = self._run(d)
            f = {x['id']: x for x in doc['index_filters']}
            lu = f['LONG_NIFTY_UP_AT_ENTRY']
            self.assertEqual(lu['unevaluable'], 0)
            # fixture longs enter 10:20-10:23; NIFTY up on S[0], S[2], S[4] -> 3 sessions x 4 longs pass
            self.assertEqual(lu['all']['pass']['n'], 12)
            self.assertEqual(lu['all']['base']['n'], 24)
            self.assertEqual(f['SHORT_NIFTY_DOWN_AT_ENTRY']['all']['pass']['n'], 12)
            # the fixture's median stock is up on even sessions too (101 vs 100): agreement = same 12
            self.assertEqual(f['LONG_NIFTY_MEDIAN_AGREE_UP']['all']['pass']['n'], 12)

    def test_missing_index_data_is_unevaluable_never_a_guess(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.build(d)
            _index_db(d, self.S, lambda k: True, skip=(self.S[1], self.S[3]))
            doc = self._run(d)
            f = {x['id']: x for x in doc['index_filters']}
            self.assertEqual(f['LONG_NIFTY_UP_AT_ENTRY']['unevaluable'], 8)        # 2 sessions x 4 longs
            self.assertEqual(f['LONG_NIFTY_UP_AT_ENTRY']['all']['base']['n'], 16)
            self.assertEqual(doc['index_signal']['coverage']['nifty']['missing'], [self.S[1], self.S[3]])
        with tempfile.TemporaryDirectory() as tmp:                                 # no index data at all
            d = Path(tmp)
            self.build(d)
            doc = self._run(d)
            for x in doc['index_filters']:
                if x['id'] == 'LONG_MEDIAN_UP_0_AT_ENTRY':         # median-stock control needs no index data
                    continue
                self.assertEqual(x['status'], 'INSUFFICIENT', x['id'])
                self.assertEqual(x['all']['base']['n'], 0)

    def test_stale_index_bar_is_unevaluable(self):
        L = self.L
        m = {'09:15': 0.0, '09:16': 0.1}
        self.assertEqual(L._at_fresh(m, '09:20'), 0.1)
        self.assertIsNone(L._at_fresh(m, '10:20'))                 # last bar an hour old: unevaluable
        self.assertIsNone(L._at_fresh({}, '10:20'))
        self.assertIsNone(L._at_fresh(m, '09:15'))                 # no completed bar before entry

    def test_live_captured_index_rows_feed_the_signal_and_never_the_median_proxy(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.build(d)
            con = sqlite3.connect(d / 'quanttrade_next.sqlite3')
            day = date.fromisoformat(self.S[0])
            for m in range(0, 120):
                t = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST) + timedelta(minutes=m)
                for key in (NIFTY, BANK, N500, 'NSE_INDEX|India VIX'):
                    con.execute('INSERT INTO candles_1m VALUES (?,?,?,?,?,?,?,?)',
                                (key, t.isoformat(), 100.0, 100, 100, 50.0, 0, 'index_feed'))
            con.commit()
            con.close()
            doc = self._run(d)
            golden = json.loads((ROOT / 'tests' / 'fixtures' / 'learn_v1_golden.json').read_text())
            self.assertEqual(json.loads(json.dumps(doc['filters'])), golden['filters'])   # proxy ignores NSE_INDEX rows
            self.assertEqual(doc['index_signal']['coverage']['nifty']['sessions'], 1)
            self.assertEqual(doc['index_signal']['coverage']['nifty']['source_counts'], {'live index_feed': 1})

    def test_explanation_compares_signals_on_a_common_subset(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.build(d)
            _index_db(d, self.S, lambda k: k % 2 == 0)
            doc = self._run(d)
            ex = doc['index_signal']['explain']['native_long']
            self.assertEqual(set(ex['signals']), {'median', 'nifty', 'banknifty', 'nifty500'})
            self.assertEqual(ex['common_n'], 24)
            self.assertTrue(all(v['up']['n'] + v['down']['n'] + v['flat_n'] == 24 for v in ex['signals'].values()))
            self.assertIn('no edge claim', doc['index_signal']['note'])

    def test_learn_source_stays_read_only(self):
        src = (ROOT / 'tools' / 'learn.py').read_text()
        for bad in ('INSERT', 'UPDATE ', 'DELETE', 'place_order', 'urlopen', 'requests.'):
            self.assertNotIn(bad, src)


class Identity(unittest.TestCase):
    def test_core_and_sprint_hashes_unchanged(self):
        from qtn.core_runtime import CORE_MODULES, files_hash
        self.assertEqual(files_hash(CORE_MODULES), '59f0ef2711600e2b')
        sys.path.insert(0, str(ROOT / 'tools'))
        import exit_sprint
        self.assertEqual(exit_sprint.load_config()[1], 'baacd3b0b5c26607')


if __name__ == '__main__':
    unittest.main()
