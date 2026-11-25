import json,unittest
from pathlib import Path
from alert_first_strategy import confluences,credits

ROOT=Path(__file__).resolve().parent
MAIN=json.loads((ROOT/'rules.json').read_text())
V21=json.loads((ROOT/'rules_shadow.json').read_text())
V22=json.loads((ROOT/'rules_staging'/'rules_shadow_v20_2.json').read_text())
EV=[dict(family='BREAKOUT DETECTOR',observed_at='2026-10-22T05:01:00+00:00'),dict(family='VOLUME BLAST DETECTOR',observed_at='2026-10-22T05:03:00+00:00')]

class V202Shadow(unittest.TestCase):
    def test_breakout_plus_volume_blast_is_one_credit_only_in_v20_2(self):
        self.assertEqual(len(credits({'BREAKOUT DETECTOR','VOLUME BLAST DETECTOR'},MAIN['alert_first'])),2)
        self.assertEqual(len(credits({'BREAKOUT DETECTOR','VOLUME BLAST DETECTOR'},V22['alert_first'])),1)
        now='2026-10-22T05:10:00+00:00'
        self.assertEqual(len(confluences(EV,'long',MAIN,now)),1)          # main/v20.1 unchanged: valid confluence
        self.assertEqual(len(confluences(EV,'long',V21,now)),1)
        self.assertEqual(confluences(EV,'long',V22,now),[])              # v20.2 needs an independent third family
        third=EV+[dict(family='EARLY MOMENTUM DISCOVERY',observed_at='2026-10-22T05:03:00+00:00')]
        self.assertEqual(len(confluences(third,'long',V22,now)),1)

    def test_v20_2_differs_from_v20_1_only_in_declared_keys(self):
        a,b=json.loads(json.dumps(V21)),json.loads(json.dumps(V22))
        for d in (a,b):
            for k in ('version','effective_from_session','purpose'):d.pop(k,None)
            d['alert_first'].pop('correlated_credit_groups',None)
            for side in ('long','short'):d[side].pop('first_new_call_ist',None)
        self.assertEqual(a,b)
        self.assertTrue(V22['shadow'])
        self.assertNotIn('first_new_call_ist',MAIN['long'])
        self.assertNotIn('correlated_credit_groups',MAIN['alert_first'])

if __name__=='__main__':unittest.main()
