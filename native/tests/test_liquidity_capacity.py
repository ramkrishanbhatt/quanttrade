"""LIQCAP_V1_RESEARCH: whole-lot liquidity ceiling service for both apps (display only, cash excluded)."""
import copy, hashlib, json, tempfile, threading, unittest
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from qtn import fixture
from qtn.app import Runtime
from qtn.bars import Bar
from qtn.config import APP_ROOT, Config
from qtn.liquidity_capacity import (POLICY, daily_reference, instrument_capacity, native_refs, p25, snapshot,
                                    window_volumes)
from qtn.server import make_handler
from qtn.timeutil import IST
from datetime import date as _date
# Fixture prices are seeded by the session date; a fixed session keeps these tests independent of the run date
# (with today's date some sessions generate no positions). Test-only; no runtime change.
FIXTURE_SESSION = _date(2026, 11, 18)

SESSION = date(2026, 11, 18)
AS_OF = datetime(2026, 11, 18, 10, 30, tzinfo=IST)
MEMBER = {'symbol': 'UNIONBANK', 'instrument_key': 'NSE_EQ|INE692A01016', 'lot_size': 1, 'instrument_type': 'EQ'}


def bars(n=30, vol=208263, end=AS_OF, **kw):
    """n completed 5m bars ending at `end` (all today)."""
    out = []
    for i in range(n):
        s = end - timedelta(minutes=5 * (n - i))
        out.append(Bar(s, 5, 1, 1, 1, 1, vol, **kw))
    return out


def daily(n=25, vol=15619722, last=date(2026, 11, 17)):
    return [{'date': last - timedelta(days=i), 'volume': vol, 'close': 1} for i in range(n)]


class Arithmetic(unittest.TestCase):
    def test_reference_file_is_the_reviewed_one_byte_for_byte(self):
        a = (APP_ROOT / 'qtn' / 'capacity_reference.py').read_bytes()
        b = (APP_ROOT / 'docs/research/2026-11-18/position_sizing/universal_liquidity_sizing/capacity_reference.py').read_bytes()
        self.assertEqual(hashlib.sha256(a).hexdigest(), hashlib.sha256(b).hexdigest())

    def test_unionbank_uniform_proxy_reproduces_reviewed_figures(self):
        r = instrument_capacity(MEMBER, bars(), daily(), AS_OF, SESSION)
        i, d = r['horizons']['intraday'], r['horizons']['delivery']
        self.assertEqual(i['liquidity_ceiling'], 1041)                     # 0.5 % of one 5m reference
        self.assertEqual(d['liquidity_ceiling'], 6247)                     # 0.5 % of six 5m references (30 min)
        self.assertEqual(i['caps']['daily_participation'], 78098)          # daily proxy is NOT the trade quantity
        self.assertEqual(i['binding'], ['entry_window', 'exit_window'])
        for h in (i, d):
            self.assertIsInstance(h['liquidity_ceiling'], int)
            self.assertIsNone(h['child_ceiling'])                          # depth/RMS/impact/eligibility unknown
            self.assertIsNone(h['remaining_ceiling'])                      # no reconciled shared allocation
            self.assertEqual(h['cash_cap'], 'OWNER_EXCLUDED')
            self.assertEqual(h['status'], 'MODELLED_LIQUIDITY_ONLY_NOT_EXECUTION_APPROVAL')

    def test_lot_rounds_down_to_verified_increment(self):
        r = instrument_capacity(dict(MEMBER, lot_size=75), bars(), daily(), AS_OF, SESSION)
        self.assertEqual(r['horizons']['intraday']['liquidity_ceiling'], 975)   # 1041 -> 13 x 75
        self.assertEqual(r['horizons']['delivery']['liquidity_ceiling'] % 75, 0)

    def test_unverified_lot_or_non_eq_is_unknown_not_one_share(self):
        for m in (dict(MEMBER, lot_size=None), dict(MEMBER, instrument_type='SG'), dict(MEMBER, lot_size=0)):
            r = instrument_capacity(m, bars(), daily(), AS_OF, SESSION)
            for h in r['horizons'].values():
                self.assertEqual(h['status'], 'UNKNOWN');self.assertNotIn('liquidity_ceiling', h)

    def test_exit_uses_thin_period_p25(self):
        b = bars(30) ; b[5].volume = 1000; b[6].volume = 1000; b[7].volume = 1000; b[8].volume = 1000; b[9].volume = 1000
        b[10].volume = 1000; b[11].volume = 1000; b[12].volume = 1000
        w, _ = window_volumes(b, AS_OF)
        self.assertEqual(w['intraday']['entry'], 208263)
        self.assertEqual(w['intraday']['exit'], 1000)                      # P25 of held bars binds the exit side
        r = instrument_capacity(MEMBER, b, daily(), AS_OF, SESSION)
        self.assertEqual(r['horizons']['intraday']['binding'], ['exit_window'])

    def test_last_completed_bar_caps_recent_median(self):
        b = bars(30); b[-1].volume = 20000
        w, _ = window_volumes(b, AS_OF)
        self.assertEqual(w['intraday']['entry'], 20000)

    def test_forming_and_partial_bars_are_excluded(self):
        b = bars(25) + [Bar(AS_OF, 5, 1, 1, 1, 1, 10 ** 12)]               # forming bar ends after as_of
        b[3].volume_partial = True
        w, lin = window_volumes(b, AS_OF)
        self.assertEqual(lin['valid_5m_bars'], 24);self.assertEqual(lin['excluded_5m_bars'], 2)
        self.assertEqual(w['intraday']['entry'], 208263)

    def test_fewer_than_20_bars_is_unknown_with_reason(self):
        r = instrument_capacity(MEMBER, bars(19), daily(), AS_OF, SESSION)
        h = r['horizons']['intraday']
        self.assertIsNone(h['liquidity_ceiling']);self.assertIn('fewer than 20 valid completed 5m bars', h['reason'])

    def test_daily_reference_is_conservative_and_never_uses_today(self):
        rows = daily(20, 1000) + [{'date': SESSION, 'volume': 10 ** 12}]
        rows[0]['volume'] = 0                                                # genuine zero session is retained
        ref, lin = daily_reference(rows, SESSION)
        # mean 950, median 1000, P25 1000 -> the smallest (mean) is used; today's 10**12 is ignored
        self.assertEqual((lin['mean20'], lin['median20'], lin['p25_20'], ref), (950.0, 1000.0, 1000, 950.0))
        self.assertEqual(lin['daily_sessions'], 20);self.assertLess(lin['last_session'], SESSION.isoformat())

    def test_daily_missing_volume_or_short_history_is_unknown(self):
        self.assertIsNone(daily_reference(daily(19), SESSION)[0])
        rows = daily(); rows[2]['volume'] = None
        self.assertIsNone(daily_reference(rows, SESSION)[0])

    def test_zero_volume_is_no_capacity_not_missing(self):
        r = instrument_capacity(MEMBER, bars(30, vol=0), daily(), AS_OF, SESSION)
        self.assertEqual(r['horizons']['intraday']['status'], 'NO_CAPACITY')
        self.assertEqual(r['horizons']['intraday']['liquidity_ceiling'], 0)

    def test_inputs_never_mutated(self):
        b, dly = bars(), daily()
        before = ([x.as_dict() for x in b], copy.deepcopy(dly))
        instrument_capacity(MEMBER, b, dly, AS_OF, SESSION)
        self.assertEqual(([x.as_dict() for x in b], dly), before)

    def test_eod_table_source_pinned_for_chartink_copy(self):
        src = (APP_ROOT / 'qtn' / 'liquidity_capacity.py').read_text()
        self.assertEqual(hashlib.sha256(src[src.index('def eod_table(payload, cards):'):].encode()).hexdigest(),
                         'db6bf9aa455f83bb2f3e30223426d5f2028afe1cdd3c1428c89944167ec544f1')   # same constant in chrome_capture_test/test_liquidity_eod.py

    def test_policy_states_cash_excluded_and_not_a_fill(self):
        self.assertIn('EXCLUDED', POLICY['cash']);self.assertIn('NOT A FILL', POLICY['label'])
        self.assertEqual((POLICY['participation'], POLICY['stress']), ('0.01', '0.5'))


class Refs(unittest.TestCase):
    def test_refs_span_all_rules_and_core_but_never_multiply(self):
        class R:
            def __init__(s, v, calls, pos): s.version, s.calls, s.positions = v, calls, pos
        class Book:
            def positions(s, active=False): return [{'symbol': 'X', 'side': 'long', 'account': 'h:score:intraday_long'}]
        class Core: book = Book()
        class D: runners = [R('MAIN', {'a': {'symbol': 'X', 'side': 'long'}}, {}),
                            R('SHADOW', {'b': {'symbol': 'X', 'side': 'long'}}, {'p': {'symbol': 'X', 'side': 'long'}}),
                            R('RESEARCH', {}, {'q': {'symbol': 'X', 'side': 'long', 'return_frozen': True}})]
        refs = native_refs(D(), Core())['X']
        self.assertEqual([r['kind'] for r in refs], ['call', 'call', 'position', 'core position'])


class Http(unittest.TestCase):
    def test_endpoint_on_fixture_day_is_read_only_and_cors_scoped(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Config({'HOME': td, 'QTN_DATA_DIR': td, 'QTN_DB': td + '/main.sqlite3', 'QTN_PROVIDER': 'fixture',
                          'QTN_RULES_CHALLENGERS': '', 'QTN_CORE_PAPER_ENABLED': '0'})
            rt = Runtime(cfg); rt.build_desk(fixture.fixture_members(), 'fixture')
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(rt))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                end = datetime.combine(rt.session, datetime.min.time(), IST).replace(hour=11)
                fixture.run_fixture_day(rt.desk, rt.session, until=end, tick_s=15)
                before = [[(p['id'], p.get('quantity')) for p in r.positions.values()] for r in rt.desk.runners]
                syms = [m['symbol'] for m in fixture.fixture_members()][:3] + ['NOTAMEMBER']
                base = 'http://127.0.0.1:%d' % httpd.server_address[1]
                req = Request(base + '/api/capacity?symbols=' + ','.join(syms), headers={'Origin': 'http://127.0.0.1:8787'})
                with urlopen(req) as resp:
                    self.assertEqual(resp.headers.get('Access-Control-Allow-Origin'), 'http://127.0.0.1:8787')
                    v = json.load(resp)
                self.assertEqual(v['policy']['id'], 'LIQCAP_V1_RESEARCH')
                self.assertIn('NOTAMEMBER', v['not_available'])
                for s in syms[:3]:
                    row = v['rows'][s]
                    self.assertEqual(set(row['horizons']), {'intraday', 'delivery'})
                    for h in row['horizons'].values():
                        self.assertIsNone(h.get('child_ceiling'))
                        q = h.get('liquidity_ceiling')
                        self.assertTrue(q is None or isinstance(q, int))
                        self.assertNotEqual(q, 100) if h.get('status') == 'UNKNOWN' else None
                fx = v['rows'][syms[0]]['horizons']
                self.assertIsInstance(fx['intraday']['liquidity_ceiling'], int)   # fixture holds 20 daily sessions
                self.assertLessEqual(fx['intraday']['liquidity_ceiling'], fx['delivery']['liquidity_ceiling'])
                evil = Request(base + '/api/capacity?symbols=X', headers={'Origin': 'http://evil.example'})
                with urlopen(evil) as resp:
                    self.assertIsNone(resp.headers.get('Access-Control-Allow-Origin'))
                with self.assertRaises(HTTPError) as e:
                    urlopen(base + '/api/capacity?symbols=' + ','.join('S%d' % i for i in range(201)))
                self.assertEqual(e.exception.code, 400)
                after = [[(p['id'], p.get('quantity')) for p in r.positions.values()] for r in rt.desk.runners]
                self.assertEqual(before, after)
            finally:
                httpd.shutdown(); httpd.server_close(); rt.stop.set(); rt.ledger.db.close()


if __name__ == '__main__':
    unittest.main()


class Eod(unittest.TestCase):
    def test_eod_export_one_row_per_instrument_never_summed(self):
        from qtn.eod import build_eod
        from qtn.liquidity_capacity import eod_table
        with tempfile.TemporaryDirectory() as td:
            cfg = Config({'HOME': td, 'QTN_DATA_DIR': td, 'QTN_DB': td + '/main.sqlite3', 'QTN_PROVIDER': 'fixture',
                          'QTN_RULES_CHALLENGERS': '', 'QTN_CORE_PAPER_ENABLED': '0'})
            rt = Runtime(cfg, session_date=FIXTURE_SESSION); rt.build_desk(fixture.fixture_members(), 'fixture')
            try:
                end = datetime.combine(rt.session, datetime.min.time(), IST).replace(hour=13)
                fixture.run_fixture_day(rt.desk, rt.session, until=end, tick_s=15)
                before = [[(p['id'], p.get('quantity'), p.get('booked_pnl')) for p in r.positions.values()] for r in rt.desk.runners]
                hp, jp = build_eod(rt.desk, Path(td) / 'reports')
                data = json.loads(jp.read_text())
                rows = data['liquidity_capacity']
                syms = [r['symbol'] for r in rows]
                self.assertEqual(len(syms), len(set(syms)))                      # one row per instrument
                n_pos = sum(len(r.positions) for r in rt.desk.runners)
                self.assertGreater(n_pos, 0)
                self.assertEqual(sum(r['cards'] for r in rows), n_pos)           # every card counted once
                self.assertTrue(all(r['intraday'] is None or isinstance(r['intraday'], int) for r in rows))
                self.assertIn('Modelled whole-share liquidity ceiling', hp.read_text())
                self.assertIn('never added up', hp.read_text())
                after = [[(p['id'], p.get('quantity'), p.get('booked_pnl')) for p in r.positions.values()] for r in rt.desk.runners]
                self.assertEqual(before, after)
            finally:
                rt.stop.set(); rt.ledger.db.close()
        rows, page = eod_table(None, {'X': 2})
        self.assertEqual(rows, [{'symbol': 'X', 'cards': 2, 'intraday': None, 'delivery': None,
                                 'status': 'UNKNOWN: capacity service unavailable', 'as_of': None,
                                 'basis': 'CURRENT VOLUME PROXY at report time; not entry-time sizing; not the 20-session time-of-day profile'}])
