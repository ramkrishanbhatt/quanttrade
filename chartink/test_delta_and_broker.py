import asyncio,json,sqlite3,unittest
from delta_update import DeltaTracker,extract_state,diff_states
import broker_api_service as b
from eod_pattern_report import generate_eod_pattern_report,r_multiple

def call(sym,ltp,status='ENTRY READY',side='long',**kw):
    c=dict(symbol=sym,side=side,session_date='2026-10-15',rules_version='v',ltp=ltp,entry_ltp=100,initial_stop=98,trailing_stop=98,target1=103.2,target2=106.8,lifecycle_status=status,tier='DIAMOND',families=['VOLUME BLAST DETECTOR'])
    c.update(kw);return c
def report(*calls,alerts=()):return dict(session_date='2026-10-15',bucket='12:50',long_lifecycle=list(calls),alerts=list(alerts))

class DeltaTests(unittest.TestCase):
    def test_first_full_then_none_then_only_changes(self):
        t=DeltaTracker({'full_snapshot_every_n_cycles':100,'ltp_change_threshold_pct':0.1})
        self.assertEqual(t.update(report(call('AAA',100),call('BBB',50)))['mode'],'full')
        self.assertEqual(t.update(report(call('AAA',100.01),call('BBB',50)))['mode'],'none')  # 0.01% < threshold
        out=t.update(report(call('AAA',101),call('BBB',50),call('CCC',10),alerts=[dict(alert='X',triggered='12:55 PM')]))
        d=out['delta'];self.assertEqual(out['mode'],'delta')
        self.assertEqual([m['symbol'] for m in d['ltp_moves']],['AAA']);self.assertEqual([c['symbol'] for c in d['new_calls']],['CCC']);self.assertEqual(len(d['new_alerts']),1)
        self.assertLess(out['approx_tokens'],out['full_state_approx_tokens'])
    def test_stop_and_target_hits_are_side_aware(self):
        s0=extract_state(report(call('AAA',103),call('SSS',97,side='short',target1=96.8,target2=93.2,trailing_stop=102)))
        s1=extract_state(report(call('AAA',103.5),call('SSS',96.5,side='short',target1=96.8,target2=93.2,trailing_stop=102)))
        d=diff_states(s0,s1);self.assertEqual({(h['symbol'],h['target']) for h in d['target_hits']},{('AAA','target1'),('SSS','target1')})
        s2=extract_state(report(call('AAA',97.9,status='EXITED — TRAIL STOP',return_frozen=True),call('SSS',96.5,side='short',target1=96.8,target2=93.2,trailing_stop=102)))
        d=diff_states(s1,s2);self.assertEqual([h['symbol'] for h in d['sl_hits']],['AAA']);self.assertEqual(d['target_hits'],[])
        self.assertEqual(d['lifecycle_changes'][0]['to'],'EXITED — TRAIL STOP')
    def test_periodic_full_snapshot_and_new_session_resync(self):
        t=DeltaTracker({'full_snapshot_every_n_cycles':3});modes=[t.update(report(call('A',100+i)))['mode'] for i in range(4)]
        self.assertEqual(modes,['full','delta','delta','full'])

class BrokerTests(unittest.TestCase):
    def setUp(self):b.STATE.execution_enabled=False;b.STATE.kill_switch=False;b.STATE.dry_run=True;b.STATE.seen.clear()
    def run_(self,c):return asyncio.run(c)
    def test_disabled_by_default_and_validation(self):
        with self.assertRaises(b.BrokerDisabledError):self.run_(b.placeOrder('TEST',1,100.0,'BUY'))
        for args in [('',1,100,'BUY'),('T',0,100,'BUY'),('T',1.5,100,'BUY'),('T',1,-1,'BUY'),('T',1,100,'HOLD')]:
            with self.assertRaises(b.BrokerError):self.run_(b.placeOrder(*args))
    def test_dry_run_idempotent_and_kill_switch(self):
        b.STATE.execution_enabled=True
        r=self.run_(b.placeOrder('test',5,100.0,'buy'));self.assertEqual(r['status'],'DRY_RUN');self.assertFalse(r['submitted'])
        self.assertTrue(self.run_(b.placeOrder('TEST',5,100.0,'BUY'))['duplicate_suppressed'])
        b.STATE.kill_switch=True
        with self.assertRaises(b.BrokerDisabledError):self.run_(b.modifyStopLoss('1',99.0))
        with self.assertRaises(b.BrokerDisabledError):self.run_(b.fetchPositions())
    def test_live_path_raises_not_implemented_until_adapters_exist(self):
        b.STATE.execution_enabled=True;b.STATE.dry_run=False
        with self.assertRaises(NotImplementedError):self.run_(b.placeOrder('TEST',5,100.0,'BUY','upstox'))
        with self.assertRaises(b.BrokerError):self.run_(b.fetchPositions('nobroker'))

class EodTests(unittest.TestCase):
    def test_report_counts_2r_and_sample_guard(self):
        db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE captured_alert_rows(session TEXT,family TEXT,triggered TEXT,first_captured TEXT,declared_count INTEGER,enumerated_count INTEGER,symbols_json TEXT)')
        db.execute('CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT)')
        db.execute("INSERT INTO captured_alert_rows VALUES('2026-10-15','TOP GAINER DETECTOR','t','t',3,2,?)",(json.dumps(['AAA','ZZZ']),))
        win=call('AAA',105,mfe_pct=5.0);flat=call('BBB',100,mfe_pct=1.0);nostop=call('CCC',100,initial_stop=None,mfe_pct=9)
        for c in (win,flat,nostop):db.execute('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',('2026-10-15','h','long',c['symbol'],json.dumps(c)))
        rep=generate_eod_pattern_report(day='2026-10-15',db=db,write=False,config=json.load(open('rules.json')))
        self.assertEqual((rep['calls'],rep['measurable_calls'],rep['calls_over_threshold']),(3,2,1))  # AAA = 2.5R; risk is 2% of entry
        self.assertEqual(r_multiple(win),2.5);self.assertIsNone(r_multiple(nostop))
        self.assertTrue(rep['mover_alerts_truncated']);self.assertEqual(rep['movers_with_alerts_but_no_call']['gainers'],1)
        self.assertEqual(rep['patterns'][0]['verdict'],'INSUFFICIENT_SAMPLE');self.assertFalse(rep['changes_rules'])
        self.assertTrue([r for r in rep['calls_detail'] if r['symbol']=='AAA'][0]['direction_aligned_with_movers'])
if __name__=='__main__':unittest.main()
