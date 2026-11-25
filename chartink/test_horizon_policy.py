"""Display-only horizon_policy (17 Nov 2026): /api/report gets {rules_version: {time_exit_ist, source}} from the rule files.
One recorded time exit -> that value; several distinct -> None (+ the list) so the UI shows HORIZON ?; unreadable or
version-less files are skipped; the cache refreshes when a file changes. Temporary fixture folder, no app state."""
import json, os, tempfile, time, unittest
from pathlib import Path


class HorizonPolicy(unittest.TestCase):
    def _w(self, p, obj):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj), encoding='utf-8')

    def test_policy_map(self):
        import live_dashboard as L
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._w(r / 'rules.json', {'version': 'main-v', 'architecture': {'time_exit_ist': '15:20'}})
            self._w(r / 'rules_active_shadows' / 'rules_c1.json', {'version': 'c1-v', 'long': {'time_exit_ist': '15:20'}, 'short': {'time_exit_ist': '15:20'}})
            self._w(r / 'rules_two.json', {'version': 'two-v', 'long': {'time_exit_ist': '15:10'}, 'short': {'time_exit_ist': '15:20'}})
            self._w(r / 'rules_none.json', {'version': 'none-v', 'long': {}})
            self._w(r / 'rules_noversion.json', {'long': {'time_exit_ist': '15:20'}})
            (r / 'rules_broken.json').write_text('{not json', encoding='utf-8')
            self._w(r / 'rules_staging' / 'rules_x.json', {'version': 'staged-v', 'time_exit_ist': '15:20'})
            p = L.horizon_policy(r)
            self.assertEqual(p['main-v'], {'time_exit_ist': '15:20', 'source': 'rules.json'})
            self.assertEqual(p['c1-v']['time_exit_ist'], '15:20')
            self.assertEqual(p['c1-v']['source'], 'rules_active_shadows/rules_c1.json')
            self.assertIsNone(p['two-v']['time_exit_ist'])
            self.assertEqual(p['two-v']['time_exit_values'], ['15:10', '15:20'])
            self.assertIsNone(p['none-v']['time_exit_ist'])
            self.assertNotIn('staged-v', p, 'staging rules are not loaded by the engine')
            self.assertEqual(set(p), {'main-v', 'c1-v', 'two-v', 'none-v'})
            # cache refresh on change
            time.sleep(0.01)
            self._w(r / 'rules.json', {'version': 'main-v', 'architecture': {'time_exit_ist': '15:15'}})
            os.utime(r / 'rules.json', None)
            self.assertEqual(L.horizon_policy(r)['main-v']['time_exit_ist'], '15:15')

    def test_real_rules_record_same_day_exit(self):
        import live_dashboard as L
        p = L.horizon_policy(Path(__file__).resolve().parent)
        main = json.loads((Path(__file__).resolve().parent / 'rules.json').read_text())['version']
        self.assertEqual(p[main]['time_exit_ist'], '15:20')

    def test_invalid_clock_values_are_not_certified(self):
        import live_dashboard as L
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            bad = {'v-99': '99:99', 'v-24': '24:00', 'v-60': '15:60', 'v-empty': '', 'v-short': '9:30', 'v-space': ' 15:20', 'v-word': 'close'}
            for i, (v, t) in enumerate(bad.items()):
                self._w(r / f'rules_{i}.json', {'version': v, 'long': {'time_exit_ist': t}})
            self._w(r / 'rules_ok.json', {'version': 'v-ok', 'long': {'time_exit_ist': '15:20'}})
            self._w(r / 'rules_int.json', {'version': 'v-int', 'long': {'time_exit_ist': 1520}})
            p = L.horizon_policy(r)
            for v, t in bad.items():
                self.assertIsNone(p[v]['time_exit_ist'], v)
                self.assertEqual(p[v]['time_exit_values'], [t])
                self.assertIn('invalid', p[v]['reason'])
            self.assertEqual(p['v-ok']['time_exit_ist'], '15:20')
            self.assertNotIn('reason', p['v-ok'])
            self.assertIsNone(p['v-int']['time_exit_ist'])
            self.assertEqual(p['v-int']['reason'], 'no time_exit_ist recorded')


if __name__ == '__main__':
    unittest.main()
