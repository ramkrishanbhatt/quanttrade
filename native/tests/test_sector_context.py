"""NATIVE-SECTOR-CONTEXT-V1 (19 Nov 2026): sector % performance from Upstox NSE sector indices. Display only."""
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from qtn.desk import SECTOR_INDICES, BENCHMARKS
from qtn.report import _sectors
from qtn.timeutil import IST

NOW = datetime(2026, 11, 19, 11, 0, tzinfo=IST)


def desk(quotes):
    return SimpleNamespace(index_quotes=quotes, cfg=SimpleNamespace(stale_after_s=90))


def q(ltp, cp, age=5):
    return {'ltp': ltp, 'cp': cp, 'recv': NOW - timedelta(seconds=age)}


class SectorContext(unittest.TestCase):
    def test_performance_highest_first_with_change_vs_previous_close(self):
        d = desk({'NSE_INDEX|Nifty IT': q(101, 100), 'NSE_INDEX|Nifty Metal': q(98, 100), 'NSE_INDEX|Nifty Auto': q(100.5, 100)})
        s = _sectors(d, NOW)
        self.assertTrue(s['available'])
        self.assertEqual([x['name'] for x in s['performance']], ['NIFTY IT', 'NIFTY AUTO', 'NIFTY METAL'])
        self.assertAlmostEqual(s['performance'][0]['change'], 1.0)
        self.assertAlmostEqual(s['performance'][-1]['change'], -2.0)
        self.assertFalse(s['stale'])
        from datetime import timezone
        self.assertEqual(s['captured_at'], (NOW - timedelta(seconds=5)).astimezone(timezone.utc).isoformat())

    def test_unavailable_when_no_sector_quotes_and_never_from_benchmarks(self):
        d = desk({'NSE_INDEX|Nifty 50': q(100, 99)})
        self.assertEqual(_sectors(d, NOW), {'available': False, 'performance': [], 'source': 'Upstox NSE sector indices'})

    def test_missing_previous_close_or_bad_values_are_left_out_not_zero(self):
        d = desk({'NSE_INDEX|Nifty IT': q(101, None), 'NSE_INDEX|Nifty Auto': q(None, 100), 'NSE_INDEX|Nifty FMCG': q(99, 100)})
        s = _sectors(d, NOW)
        self.assertEqual([x['name'] for x in s['performance']], ['NIFTY FMCG'])

    def test_stale_quotes_are_flagged(self):
        s = _sectors(desk({'NSE_INDEX|Nifty IT': q(101, 100, age=600)}), NOW)
        self.assertTrue(s['stale'])
        self.assertTrue(s['performance'][0]['stale'])

    def test_sector_keys_are_real_upstox_index_keys_and_disjoint_from_benchmarks(self):
        self.assertFalse(set(SECTOR_INDICES) & set(BENCHMARKS))
        here = Path(__file__).resolve().parents[1]
        p = next((c for c in (here / 'data' / 'instruments_NSE.json',
                              here.parents[1] / 'quanttrade_next' / 'data' / 'instruments_NSE.json') if c.exists()), None)
        if p is None:
            self.skipTest('instrument master not present in this checkout')
        keys = {r['instrument_key'] for r in json.loads(p.read_text()) if r.get('segment') == 'NSE_INDEX'}
        self.assertEqual(set(SECTOR_INDICES) - keys, set())

    def test_desk_routes_sector_quotes_to_index_quotes_only(self):
        from qtn.desk import Desk
        from qtn.config import Config
        from qtn.ledger import Ledger
        from tests.test_engine import MAIN, D
        from tests.test_review_p1 import known_fields
        dk = Desk(Config({'HOME': '/tmp'}), Ledger(':memory:'), [{'symbol': 'AAA', 'instrument_key': 'NSE_EQ|A'}],
                  [MAIN], D, 'fixture', known_fields())
        dk.on_quote({'key': 'NSE_INDEX|Nifty IT', 'ltp': 101.0, 'cp': 100.0, 'recv': NOW, 'ltt': NOW})
        self.assertIn('NSE_INDEX|Nifty IT', dk.index_quotes)
        self.assertNotIn('NSE_INDEX|Nifty IT', dk.quotes)
        self.assertNotIn('NSE_INDEX|Nifty IT', dk.index_hist)          # regime history stays benchmark-only

    def test_market_availability_still_means_benchmarks_only(self):
        import inspect
        from qtn import report
        self.assertIn('any(k in desk.index_quotes for k in BENCHMARKS)', inspect.getsource(report))


if __name__ == '__main__':
    unittest.main()
