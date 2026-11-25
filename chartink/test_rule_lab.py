import json
import sqlite3
import unittest
from datetime import datetime
from rule_lab import evaluate, process, setup

class RuleLabTests(unittest.TestCase):
    def test_entry_window_does_not_disable_exits(self):
        db=sqlite3.connect(':memory:');setup(db)
        c={'id':'cutoff','side':'long','stop_field':'stop','entry':{'all':[
            {'field':'entry_minutes_ist','op':'<','value':840},
            {'field':'ltp','op':'>','value':0}]}}
        for i,t,bucket,rows in [(1,'2026-10-12T08:29:00+00:00','12th Oct, 1:59pm',{'A':{'ltp':100,'stop':99}}),
                              (2,'2026-10-12T08:31:00+00:00','12th Oct, 2:01pm',{'A':{'ltp':98,'stop':97},'B':{'ltp':100,'stop':99}})]:
            process(db,(i,t,bucket),[c],rows,datetime.fromisoformat(t))
        trials=[json.loads(r[0]) for r in db.execute('select payload from lab_trials')]
        self.assertEqual(len(trials),1)
        self.assertEqual(trials[0]['state'],'TRAIL HIT')

    def test_short_missing_and_stale(self):
        db=sqlite3.connect(':memory:');setup(db)
        c={'id':'short','side':'short','stop_field':'stop','entry':{'field':'ltp','op':'<','value':101}}
        def step(i,row):
            t='2026-10-09T04:%02d:00+00:00'%i
            return process(db,(i,t,'9th Oct, 9:%02dam'%(30+i)),[c],row,datetime.fromisoformat(t))
        step(1,{'ABC':{'ltp':100,'stop':102}})
        step(2,{'ABC':{'ltp':98,'stop':99}})
        step(3,{})
        trial=json.loads(db.execute('select payload from lab_trials').fetchone()[0])
        self.assertTrue(trial['stale']);self.assertEqual(trial['stop'],99)
        step(4,{'ABC':{'ltp':99.5,'stop':101}})
        trial=json.loads(db.execute('select payload from lab_trials').fetchone()[0])
        self.assertEqual(trial['state'],'TRAIL HIT')
        self.assertAlmostEqual(trial['result_pct'],.5)

    def test_unknown_logic(self):
        a={'field':'x','op':'>','value':0}
        self.assertIsNone(evaluate(a,{}))
        self.assertFalse(evaluate({'all':[a,{'field':'y','op':'>','value':0}]},{'y':-1}))
        self.assertTrue(evaluate({'any':[a,{'field':'y','op':'>','value':0}]},{'y':1}))

    def test_independent_and_stop_order(self):
        db=sqlite3.connect(':memory:');setup(db)
        c={'id':'a','side':'long','stop_field':'stop','entry':{'field':'ltp','op':'>','value':99}}
        d=dict(c,id='b',entry={'field':'ltp','op':'>','value':101})
        def step(i,p,stop):
            t='2026-10-09T04:%02d:00+00:00'%i
            process(db,(i,t,'9th Oct, 9:%02dam'%(30+i)),[c,d],{'ABC':{'ltp':p,'stop':stop}},datetime.fromisoformat(t))
        step(1,100,98);step(1,100,98)
        self.assertEqual(db.execute('select count(*) from lab_trials').fetchone()[0],1)
        step(2,102,101)
        trials=[json.loads(r[0]) for r in db.execute('select payload from lab_trials')]
        self.assertEqual(sorted(t['entry'] for t in trials),[100,102])
        step(3,100.5,100)
        trials=[json.loads(r[0]) for r in db.execute('select payload from lab_trials')]
        self.assertTrue(all(t['state']=='TRAIL HIT' for t in trials))
        self.assertTrue(any(t['profit_protection_reached'] and t['result_pct']>0 for t in trials))
        step(4,110,108)
        self.assertEqual(db.execute("select count(*) from lab_events where kind='EXIT'").fetchone()[0],2)

if __name__=='__main__':unittest.main()
