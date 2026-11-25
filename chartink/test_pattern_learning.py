import unittest,sqlite3,tempfile,json
from pathlib import Path
from pattern_learning import learn

class LearningTests(unittest.TestCase):
    def test_unresolved_exclusion_and_idempotency(self):
        with tempfile.TemporaryDirectory() as root:
            db=sqlite3.connect(str(Path(root)/'quanttrade_evidence.sqlite3'));db.execute('CREATE TABLE architecture_calls(payload)')
            base=dict(session_date='2026-10-14',rules_version='test',config_hash='hash',side='long',entry_time='2026-10-14T04:00:00+00:00',entry_ltp=100,families=['BREAKOUT'],group_scoring=None,mfe_pct=2,mae_pct=-1)
            for symbol,closed,ret in [('WIN',True,1),('LOSS',True,-1),('OPEN',False,10)]:
                db.execute('INSERT INTO architecture_calls VALUES(?)',(json.dumps(dict(base,symbol=symbol,return_frozen=closed,gain_since_entry_pct=ret)),))
            db.commit();db.close();a=learn(root);b=learn(root);self.assertEqual(a['observations'],3);self.assertEqual(b['observations'],3);p=b['patterns'][0];self.assertEqual(p['closed_n'],2);self.assertEqual(p['unresolved_n'],1);self.assertEqual(p['positive_closed_pct'],50);self.assertEqual(p['mean_closed_pct'],0);self.assertFalse(p['auto_promote'])

if __name__=='__main__':unittest.main()
