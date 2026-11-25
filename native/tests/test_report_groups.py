"""Display-only: /api/report adds scanner-group chips to Main calls from Main's OWN ruleset (same as Core's view).
Nothing else in the report changes; a failure is labelled, never fatal. Temporary fixture runtime."""
import json, tempfile, unittest
from datetime import datetime


class ReportGroups(unittest.TestCase):
    def _get(self, rt):
        from qtn.server import make_handler
        out = []
        h = object.__new__(make_handler(rt))
        h.path, h.headers = '/api/report', {}
        h._send = lambda code, typ, body, *a: out.append((code, json.loads(body)))
        h.do_GET()
        return out[-1]

    def test_main_calls_carry_groups_from_main_ruleset(self):
        from qtn.app import Runtime
        from qtn.config import Config
        from qtn import fixture
        from qtn.gems import evidence_groups
        from qtn.report import build_report
        from qtn.timeutil import IST
        with tempfile.TemporaryDirectory() as td:
            cfg = Config({'HOME': td, 'QTN_DATA_DIR': td, 'QTN_DB': td + '/main.sqlite3', 'QTN_PROVIDER': 'fixture',
                          'QTN_RULES_CHALLENGERS': '', 'UPSTOX_API_KEY': '', 'UPSTOX_API_SECRET': ''})
            rt = Runtime(cfg)
            rt.build_desk(fixture.fixture_members(), 'fixture')
            d = rt.desk
            T = datetime.combine(d.session, datetime.min.time(), IST).replace(hour=11)
            fixture.run_fixture_day(d, d.session, until=T, tick_s=15)
            code, rep = self._get(rt)
            self.assertEqual(code, 200)
            calls = rep['long_lifecycle'] + rep['short_lifecycle']
            self.assertTrue(calls, 'fixture day produced Main calls')
            main = next(r for r in d.runners if r.role == 'MAIN' and not r.monitor_only)
            cmap = {f['name']: f.get('credit_group') for f in main.rs['families']}
            for c in calls:
                self.assertEqual(c['groups'], json.loads(json.dumps(evidence_groups(c.get('families'), main.rs))))
                for g in c['groups']:
                    if g['credits']:
                        self.assertTrue(all(cmap.get(f) == g['credit_group'] for f in g['families']))
            # Nothing else changed: the report minus the added field equals build_report.
            base = json.loads(json.dumps(build_report(d), default=str))
            for c in rep['long_lifecycle'] + rep['short_lifecycle']:
                c.pop('groups')
            for k in ('long_lifecycle', 'short_lifecycle', 'shadow_calls', 'rules_version'):
                self.assertEqual(json.dumps(rep[k], sort_keys=True, default=str), json.dumps(base[k], sort_keys=True, default=str))
            self.assertNotIn('groups_error', rep)

    def test_failure_is_labelled_not_fatal(self):
        from qtn.app import Runtime
        from qtn.config import Config
        from qtn import fixture
        from qtn.timeutil import IST
        import qtn.gems as gems
        with tempfile.TemporaryDirectory() as td:
            cfg = Config({'HOME': td, 'QTN_DATA_DIR': td, 'QTN_DB': td + '/main.sqlite3', 'QTN_PROVIDER': 'fixture',
                          'QTN_RULES_CHALLENGERS': '', 'UPSTOX_API_KEY': '', 'UPSTOX_API_SECRET': ''})
            rt = Runtime(cfg)
            rt.build_desk(fixture.fixture_members(), 'fixture')
            d = rt.desk
            fixture.run_fixture_day(d, d.session, until=datetime.combine(d.session, datetime.min.time(), IST).replace(hour=11), tick_s=15)
            orig = gems.evidence_groups
            def boom(*a):
                raise ValueError('boom')
            gems.evidence_groups = boom
            try:
                code, rep = self._get(rt)
            finally:
                gems.evidence_groups = orig
            self.assertEqual(code, 200)
            self.assertEqual(rep.get('groups_error'), 'ValueError')
            self.assertTrue(rep['long_lifecycle'] + rep['short_lifecycle'])
            self.assertTrue(all('groups' not in c for c in rep['long_lifecycle'] + rep['short_lifecycle']))

    def test_failure_after_first_row_is_all_or_nothing_then_recovers(self):
        """A mapping failure part-way through attaches NO groups to any row (no half-enriched report);
        the next request without the failure carries groups again and no error label."""
        from qtn.app import Runtime
        from qtn.config import Config
        from qtn import fixture
        from qtn.timeutil import IST
        import qtn.gems as gems
        with tempfile.TemporaryDirectory() as td:
            cfg = Config({'HOME': td, 'QTN_DATA_DIR': td, 'QTN_DB': td + '/main.sqlite3', 'QTN_PROVIDER': 'fixture',
                          'QTN_RULES_CHALLENGERS': '', 'UPSTOX_API_KEY': '', 'UPSTOX_API_SECRET': ''})
            rt = Runtime(cfg)
            rt.build_desk(fixture.fixture_members(), 'fixture')
            d = rt.desk
            fixture.run_fixture_day(d, d.session, until=datetime.combine(d.session, datetime.min.time(), IST).replace(hour=11), tick_s=15)
            orig = gems.evidence_groups
            n = {'calls': 0}
            def second_fails(*a):
                n['calls'] += 1
                if n['calls'] >= 2:
                    raise ValueError('boom')
                return orig(*a)
            gems.evidence_groups = second_fails
            try:
                code, rep = self._get(rt)
            finally:
                gems.evidence_groups = orig
            calls = rep['long_lifecycle'] + rep['short_lifecycle']
            self.assertGreaterEqual(len(calls), 2, 'need two rows to prove atomicity')
            self.assertGreaterEqual(n['calls'], 2)
            self.assertEqual(code, 200)
            self.assertEqual(rep.get('groups_error'), 'ValueError')
            self.assertTrue(all('groups' not in c for c in calls), 'no half-enriched rows')
            code2, rep2 = self._get(rt)
            self.assertEqual(code2, 200)
            self.assertNotIn('groups_error', rep2)
            self.assertTrue(all('groups' in c for c in rep2['long_lifecycle'] + rep2['short_lifecycle']))


if __name__ == '__main__':
    unittest.main()
