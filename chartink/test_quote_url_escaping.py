"""QUOTE-URL-ESCAPING-V1 (19 Nov 2026): every local /api/quotes request must URL-encode its symbol list.

An unescaped 'M&M' ends the `symbols` parameter, so the server never sees M&M or any later symbol in that batch
(Astra reproduction: ICIL,M&M,PATANJALI,SAREGAMA -> server decodes ICIL,M). These tests drive the INSTALLED functions
(no copied/patched source): MAST _fetch_quotes (sized route), run_quotes policy-off legacy route, run_quotes sized
route, and paper_bridge.fetch. Offline: urlopen is replaced by a fake local server that decodes like a real one.
"""
import io
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import mast_weekly_chartink as M
import paper_bridge
import paper_quantity

SPECIAL = ['ICIL', 'M&M', 'PATANJALI', 'SAREGAMA']
MANY = ['M&M', 'M&MFIN', 'J&KBANK'] + ['S%03d' % i for i in range(410)]


class FakeServer:
    """Decodes the query exactly as the Native server would (parse_qs) and records every batch."""
    def __init__(self, test):
        self.test, self.batches = test, []

    def __call__(self, url, timeout=None):
        query = parse_qs(urlsplit(url).query)
        self.test.assertEqual(set(query), {'symbols'}, url)        # nothing leaked into extra parameters
        syms = query['symbols'][0].split(',')
        self.test.assertLessEqual(len(syms), 200)
        self.batches.append(syms)
        return io.BytesIO(json.dumps({'quotes': {s: {'status': 'OK', 'ltp': 1.0} for s in syms}}).encode())


def book_for(symbols):
    applied = {}
    return SimpleNamespace(signals=lambda state=None: [],
                           positions=lambda states=None: [{'symbol': s} for s in symbols],
                           on_quote=lambda sym, q, *a: applied.update({sym: q})), applied


class MastFetchQuotes(unittest.TestCase):
    def test_ampersand_does_not_drop_it_or_following_symbols(self):
        srv = FakeServer(self)
        with patch.object(M, 'urlopen', srv):
            out = M._fetch_quotes(SPECIAL, 'http://127.0.0.1:8788')
        self.assertEqual(set(out), set(SPECIAL))

    def test_multi_batch_complete_and_special_symbols_roundtrip(self):
        srv = FakeServer(self)
        with patch.object(M, 'urlopen', srv):
            out = M._fetch_quotes(MANY, 'http://127.0.0.1:8788')
        self.assertEqual(set(out), set(MANY))
        self.assertEqual(sorted(s for b in srv.batches for s in b), sorted(MANY))   # each symbol requested once
        self.assertEqual(len(srv.batches), 3)


class MastRunQuotes(unittest.TestCase):
    NOW = datetime(2026, 11, 20, 4, 0, tzinfo=timezone.utc)

    def test_policy_off_legacy_route_prices_every_held_symbol(self):
        book, applied = book_for(SPECIAL)
        srv = FakeServer(self)
        with patch.object(M, 'urlopen', srv), patch.object(paper_quantity, 'load_policy', lambda now: None):
            out = M.run_quotes({}, book, self.NOW)
        self.assertEqual(set(applied), set(SPECIAL))
        self.assertTrue(all(applied.values()), applied)           # every symbol got a real quote, none None

    def test_sized_route_fetch_uses_the_encoded_helper(self):
        book, _ = book_for(SPECIAL)
        srv, seen = FakeServer(self), {}

        def run_sized(book, syms, fetch, clock, sizer_for, ident):
            seen.update(fetch(syms))
            return {}, seen, {}
        import mast_sized
        policy = {'id': paper_quantity.ID, 'enabled': True}
        with patch.object(M, 'urlopen', srv), patch.object(paper_quantity, 'load_policy', lambda now: policy), \
                patch.object(paper_quantity, 'identity', lambda p, f: 'test'), \
                patch.object(mast_sized, 'run_sized', run_sized):
            out = M.run_quotes({}, book, self.NOW, clock=lambda: self.NOW)
        self.assertEqual(set(seen), set(SPECIAL))
        self.assertEqual(out['_coverage']['ok'], len(SPECIAL))


class PaperBridgeFetch(unittest.TestCase):
    def setUp(self):
        paper_bridge._cache.update(key=None, t=0.0, data={})

    def test_bridge_prices_ampersand_and_following_symbols(self):
        srv = FakeServer(self)
        with patch.object(paper_bridge.urllib.request, 'urlopen', srv):
            out = paper_bridge.fetch(SPECIAL)
        self.assertEqual({k for k in out if not k.startswith('__')}, set(SPECIAL))


if __name__ == '__main__':
    unittest.main()
