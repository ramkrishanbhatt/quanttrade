"""UI-only: /api/gems account counts and account_returns come from one consistent Core state. Temporary fixtures."""
import json, tempfile, unittest
from datetime import timedelta
from tests.test_core_paper import T, candidate, q


class Snapshot(unittest.TestCase):
    def test_gems_accounts_and_returns_from_one_state(self):
        from qtn.app import Runtime
        from qtn.config import Config
        from qtn.server import make_handler
        with tempfile.TemporaryDirectory() as td:
            cfg = Config({'HOME': td, 'QTN_DATA_DIR': td, 'QTN_DB': td + '/main.sqlite3', 'QTN_PROVIDER': 'fixture',
                          'QTN_RULES_CHALLENGERS': '', 'QTN_CORE_PAPER_ENABLED': '1', 'UPSTOX_API_KEY': '', 'UPSTOX_API_SECRET': ''})
            rt = Runtime(cfg)
            rt.build_desk([], 'fixture')
            b = rt.core.book
            b.boundary([candidate()], T)
            b.observe_quote(q(), T + timedelta(seconds=1))
            original = rt.core.view

            def concurrent_fill():   # a worker fill between two separate reads would make them disagree
                v = original(T + timedelta(seconds=2))
                b.observe_quote(q(price=98, t=T + timedelta(seconds=3)), T + timedelta(seconds=3))
                b.observe_quote(q(price=97, t=T + timedelta(seconds=4)), T + timedelta(seconds=4))
                return v
            rt.core.view = concurrent_fill
            out = []
            h = object.__new__(make_handler(rt))
            h.path, h.headers = '/api/gems', {}
            h._send = lambda code, typ, body, *a: out.append((code, json.loads(body)))
            try:
                h.do_GET()
                code, v = out[-1]
                self.assertEqual(code, 200)
                checked = 0
                for a in v['accounts']:
                    if a['id'] in v['account_returns']:
                        self.assertEqual(a['open'], v['account_returns'][a['id']]['open'])
                        checked += 1
                self.assertGreater(checked, 0)
            finally:
                rt.stop.set(); rt.core.close(); rt.ledger.db.close()


if __name__ == '__main__':
    unittest.main()
