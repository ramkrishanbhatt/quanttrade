import json,sqlite3,unittest
from datetime import datetime
from pathlib import Path
from alert_first_strategy import evaluate,confluences,run,liquidity,universe_excluded,early_cutoff,is_early
from architecture_strategy import advance,wick_extremes

def cfg():return json.loads(Path(__file__).with_name('rules.json').read_text())
POL=cfg()['architecture']
ENTRY='2026-10-16T05:00:00+00:00'  # 10:30 IST

def call(side='long'):
    s=1 if side=='long' else -1
    return dict(side=side,entry_ltp=100,entry_time=ENTRY,trailing_stop=100-s*1.0,initial_stop=100-s*1.0,target1=100+s*1.6,target2=100+s*3.4,
                trailing_history=[],mfe_pct=0,mae_pct=0,exit_families=[],return_frozen=False,last_observed_capture=ENTRY)
def obs(minute,second=30):return '2026-10-16T05:%02d:%02d+00:00'%(minute,second)
def bars(h,l,o,**kw):
    r={'5m high':h,'5m low':l,'5m open':o,'1m high':h,'1m low':l,'1m open':o,'vwap':100,'15m vwap':100,'15m avg true range':.5};r.update(kw);return r

class Wick(unittest.TestCase):
    def test_policy_on(self):self.assertTrue(POL['wick_exits'])
    def test_wick_hits_t2_though_ltp_never_did(self):
        c=advance(call(),102,obs(11),bars(103.6,101.9,102),[],POL)
        self.assertTrue(c['return_frozen']);self.assertIn('T2',c['lifecycle_status']);self.assertAlmostEqual(c['gain_since_entry_pct'],3.4)
        self.assertIn('NOT A FILL',c['return_basis'])
    def test_legacy_ltp_only_does_not_exit(self):
        p=dict(POL,wick_exits=False);c=advance(call(),102,obs(11),bars(103.6,101.9,102),[],p)
        self.assertFalse(c['return_frozen'])
    def test_wick_hits_stop_ltp_above(self):
        c=advance(call(),100.5,obs(11),bars(100.9,98.7,100.4),[],POL)
        self.assertTrue(c['return_frozen']);self.assertIn('TRAIL STOP',c['lifecycle_status']);self.assertLess(c['gain_since_entry_pct'],0)
    def test_ambiguous_same_snapshot_books_stop(self):
        c=advance(call(),101,obs(11),bars(104,98.5,101),[],POL)
        self.assertIn('AMBIGUOUS',c['lifecycle_status']);self.assertLess(c['gain_since_entry_pct'],0);self.assertTrue(c['ambiguous_same_snapshot'])
    def test_gap_through_stop_fills_worse_of_open(self):
        c=advance(call(),98,obs(11),bars(98.5,97.5,98.2),[],POL)
        self.assertLessEqual(c['exit_signal_ltp'],98.2)
    def test_bar_that_started_before_entry_is_ignored(self):
        # entry at 05:03:00; 5m bar started 05:00 -> its wick may predate the order
        k=call();k['entry_time']='2026-10-16T05:03:20+00:00';k['last_observed_capture']=k['entry_time']
        c=advance(k,100.5,obs(4),bars(104,98,100),[],POL)
        self.assertFalse(c['return_frozen'])
    def raised_trail(self):
        # 10:36:30 IST: rally raises the trail to 102.2 mid-way through the 10:35 5m bar, whose low (101) printed earlier
        k=call();k['entry_time']=k['last_observed_capture']='2026-10-16T05:00:30+00:00';k['trailing_stop']=98.0;k['target1'],k['target2']=103.2,106.8  # 2R risk: targets stay out of reach
        c=advance(k,103,obs(6),bars(103,101,101.5,**{'1m low':102.8,'1m open':102.9,'15m vwap':104,'15m avg true range':1}),[],POL)
        self.assertFalse(c['return_frozen']);self.assertAlmostEqual(c['trailing_stop'],102.2)
        return c
    def test_wick_before_trail_was_raised_does_not_stop_out(self):
        # 10:38:30: same 5m bar still forming with its old 101 low; price never traded below 103.6 since the stop moved
        c=advance(self.raised_trail(),104,obs(8),bars(104,101,101.5,**{'1m low':103.6,'1m open':103.7,'15m vwap':104,'15m avg true range':1}),[],POL)
        self.assertFalse(c['return_frozen']);self.assertNotIn('EXIT',c['lifecycle_status'])
    def test_wick_after_trail_was_raised_still_stops_out(self):
        # 10:41:30: a new 5m bar (10:40) and 1m bar that began after the raise dip to 102.0 <= 102.2
        c=advance(self.raised_trail(),103,obs(11),bars(103.5,102.0,103.2,**{'15m vwap':104,'15m avg true range':1}),[],POL)
        self.assertTrue(c['return_frozen']);self.assertIn('TRAIL STOP',c['lifecycle_status']);self.assertIn('WICK',c['return_basis'])
    def test_first_exit_freezes_and_later_ticks_only_update_after_exit(self):
        c=advance(call(),102,obs(11),bars(103.6,101.9,102),[],POL);g=c['gain_since_entry_pct']
        c2=advance(c,90,obs(14),bars(95,89,90),[],POL)
        self.assertEqual(c2['gain_since_entry_pct'],g);self.assertIn('after_exit_pct',c2)
    def test_short_side_mirror(self):
        c=advance(call('short'),98,obs(11),bars(98.2,96.4,98),[],POL)
        self.assertTrue(c['return_frozen']);self.assertIn('T2',c['lifecycle_status']);self.assertAlmostEqual(c['gain_since_entry_pct'],3.4)
    def test_time_exit_without_quote_is_pending_not_priced(self):
        c=advance(call(),None,'2026-10-16T09:50:00+00:00',{},[],POL)  # 15:20 IST
        self.assertFalse(c.get('return_frozen'));self.assertIn('NO QUOTE',c['lifecycle_status'])
    def test_extremes_helper(self):
        self.assertIsNone(wick_extremes({},obs(11),ENTRY,POL))

class Strict(unittest.TestCase):
    def row(self):return {'symbol':'TEST','ltp':100,'vwap':99,'15m vwap':99,'15m supertrend(7,3)':105,'5m close':100,'5m open':99,'1m open':99,'1m buy orders quantity':60,'1m sell order quantity':40,'5m buy/sell qty ratio':1.4,'vo 20 sma - v/smar':1,'5m low':99,'5m high':100,'daily volume':2000000,'15m avg true range':.2,'prev 15m high':100}
    def bucket(self,side='long',extra=()):
        names=(['BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR'] if side=='long' else ['RISK-OFF / LONG EXIT STATE','EXHAUSTION + SELLER DOMINANCE DETECTOR'])+list(extra)
        t='2026-10-14T03:50:00+00:00'
        return confluences([dict(family=f,observed_at=t,first_captured=t) for f in names],side,cfg(),'2026-10-14T03:55:00+00:00')[0]
    NOW='2026-10-14T05:00:00+00:00'  # 10:30 IST
    def test_all_three_layers_confirm_and_supertrend_not_required(self):
        e=evaluate(self.row(),self.bucket(),'long',cfg(),self.NOW);self.assertTrue(e['confirmed']);self.assertTrue(e['strict_layers'])
    def test_ratio_below_threshold_fails(self):
        r=self.row();r['5m buy/sell qty ratio']=1.29;self.assertFalse(evaluate(r,self.bucket(),'long',cfg(),self.NOW)['confirmed'])
    def test_missing_ratio_fails_not_passes(self):
        r=self.row();del r['5m buy/sell qty ratio'];self.assertFalse(evaluate(r,self.bucket(),'long',cfg(),self.NOW)['confirmed'])
    def test_volume_blast_alert_required(self):
        b=self.bucket();b['families']=[f for f in b['families'] if f!='VOLUME BLAST DETECTOR']
        self.assertFalse(evaluate(self.row(),b,'long',cfg(),self.NOW)['confirmed'])
    def test_cumulative_volume_ratio_cannot_substitute_for_blast(self):
        b=self.bucket();b['families']=[f for f in b['families'] if f!='VOLUME BLAST DETECTOR'];r=self.row();r['vo 20 sma - v/smar']=5
        self.assertFalse(evaluate(r,b,'long',cfg(),self.NOW)['confirmed'])
    def test_15m_vwap_required_after_cutoff(self):
        r=self.row();r['15m vwap']=101;e=evaluate(r,self.bucket(),'long',cfg(),self.NOW);self.assertEqual(e['classification'],'REJECT')
    def test_15m_ignored_before_cutoff(self):
        r=self.row();r['15m vwap']=101;e=evaluate(r,self.bucket(),'long',cfg(),'2026-10-14T03:55:00+00:00');self.assertTrue(e['confirmed']);self.assertTrue(e['early_15m_excluded'])
    def test_cutoff_helper_honours_config(self):
        c=cfg();c['alert_first']['ignore_15m_before_ist']='09:45'
        self.assertEqual(early_cutoff(c),'09:45');self.assertTrue(is_early('2026-10-14T04:10:00+00:00',c));self.assertFalse(is_early('2026-10-14T04:10:00+00:00',cfg()))
    def test_short_needs_ratio_at_most_07(self):
        r=self.row();r.update({'ltp':98,'vwap':99,'15m vwap':99,'5m buy/sell qty ratio':.7});b=self.bucket('short')
        self.assertTrue(evaluate(r,b,'short',cfg(),self.NOW)['confirmed'])
        r['5m buy/sell qty ratio']=.71;self.assertFalse(evaluate(r,b,'short',cfg(),self.NOW)['confirmed'])

class Universe(unittest.TestCase):
    def test_liquidity(self):
        c=cfg()
        self.assertEqual(liquidity({'ltp':50,'daily volume':1500000},c),'PASS')      # shares
        self.assertEqual(liquidity({'ltp':2500,'daily volume':50000},c),'PASS')      # 12.5 Cr turnover
        self.assertEqual(liquidity({'ltp':20,'daily volume':400000},c),'FAIL')       # 0.8 Cr, 0.4M
        self.assertEqual(liquidity({'ltp':20},c),'NOT AVAILABLE')
    def test_exclusions(self):
        c=cfg()
        for s in ('CENTEXT-RE','NATCO-RE','NIFTYBEES','GOLDBEES','NEXT50IETF','HEALTHADD','NIFTY50','SENSEX','SOMEETF','ABC-W1','LIQUIDBEES'):
            self.assertTrue(universe_excluded(s,c),s)
        for s in ('RELIANCE','TCS','INFY','NATCOPHARM','M&M','BAJAJ-AUTO','MCDOWELL-N'):
            self.assertFalse(universe_excluded(s,c),s)

class FunnelRun(unittest.TestCase):
    def db(self,symbol):
        db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE browser_snapshots(id INTEGER PRIMARY KEY,source TEXT,captured_at_utc TEXT,tables_json TEXT,capture_metadata_json TEXT,links_json TEXT)')
        h=['ALERT NAME','TRIGGERED AT','COUNT','STOCKS']
        rows=[['Alert for '+f,'Fri, Oct 16, 2026 10:25 AM','1',symbol] for f in ('BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR')]
        meta=dict(reader='direct-url-incremental-v2',day_selected=True,verified_date='2026-10-16',continuity=True)
        db.execute('INSERT INTO browser_snapshots(source,captured_at_utc,tables_json,capture_metadata_json,links_json) VALUES(?,?,?,?,?)',('chartink_alerts','2026-10-16T04:59:30+00:00',json.dumps([dict(headers=h,rows=rows)]),json.dumps(meta),'[]'))
        return db
    def go(self,symbol,**over):
        r={'symbol':symbol,'ltp':100,'vwap':99.5,'15m vwap':99.4,'15m supertrend(7,3)':90,'5m close':100,'5m open':99.5,'1m open':99.5,'1m buy orders quantity':60,'1m sell order quantity':40,'5m buy/sell qty ratio':1.5,'vo 20 sma - v/smar':3,'5m low':99.5,'5m high':100,'daily volume':3000000,'15m avg true range':.2,'prev 15m high':100,'daily buy avg qty':10}
        r.update(over);db=self.db(symbol)
        out=run(db,{'BREAKOUT DETECTOR':{symbol:r}},'2026-10-16T05:00:00+00:00','16th Oct, 10:30am',cfg(),datetime.fromisoformat('2026-10-16T05:00:00+00:00'))
        return db,out
    def test_diamond_call_created_with_config_targets_and_funnel_row(self):
        db,(calls,diag,digest,watch)=self.go('GOODCO')
        self.assertEqual([c['symbol'] for c in calls],['GOODCO']);c=calls[0]
        r=cfg()['architecture']['target_r_multiples'];risk=c['entry_ltp']-c['initial_stop']
        self.assertAlmostEqual(c['target2'],c['entry_ltp']+risk*r[1]);self.assertAlmostEqual(c['target1'],c['entry_ltp']+risk*r[0])
        row=db.execute('SELECT blockers_json FROM admission_funnel WHERE symbol=?',('GOODCO',)).fetchone();self.assertEqual(json.loads(row[0]),[])
    def test_illiquid_blocked_and_logged(self):
        db,(calls,diag,_,_)=self.go('PENNYCO',**{'daily volume':200000,'ltp':100})
        self.assertEqual(calls,[]);self.assertIn('LIQUIDITY_INSUFFICIENT',json.loads(db.execute('SELECT blockers_json FROM admission_funnel').fetchone()[0]))
    def test_rights_entitlement_never_traded(self):
        db,(calls,diag,_,_)=self.go('CENTEXT-RE')
        self.assertEqual(calls,[]);self.assertEqual(json.loads(db.execute("SELECT blockers_json FROM admission_funnel WHERE symbol='CENTEXT-RE'").fetchone()[0]),['UNIVERSE_EXCLUDED'])
    def test_excluded_symbol_not_evaluated(self):
        db,(calls,diag,_,_)=self.go('NIFTYBEES')
        self.assertEqual(calls,[]);self.assertEqual(db.execute('SELECT COUNT(*) FROM alert_discoveries').fetchone()[0],0)

if __name__=='__main__':unittest.main()

class Summary(unittest.TestCase):
    def test_summary_small_and_correct(self):
        import tempfile,os,generate_daily_summary as g
        d=tempfile.mkdtemp();path=os.path.join(d,'t.sqlite3');db=sqlite3.connect(path)
        db.execute('CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT,PRIMARY KEY(session,hash,side,symbol))')
        db.execute('CREATE TABLE admission_funnel(observed TEXT,hash TEXT,side TEXT,symbol TEXT,classification TEXT,groups_json TEXT,blockers_json TEXT,detail_json TEXT)')
        for i in range(60):
            win=i%3==0;c=dict(side='long',symbol='S%d'%i,families=['BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY'],risk_pct=1.0,return_frozen=i<30,gain_since_entry_pct=3.4 if win else -1.0,rules_version='v20')
            db.execute('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',('2026-10-16','h','long','S%d'%i,json.dumps(c)))
            db.execute('INSERT INTO admission_funnel VALUES(?,?,?,?,?,?,?,?)',('2026-10-16T05:00:%02d+00:00'%(i%60),'h','long','S%d'%i,'x','{}',json.dumps(['LIQUIDITY_INSUFFICIENT','NOT_CONFIRMED']),'{}'))
        db.commit();db.close();out=os.path.join(d,'summary.json')
        s=g.main(['--db',path,'--session','2026-10-16','--out',out])
        self.assertLess(os.path.getsize(out),2048);self.assertEqual(s['closed'],30);self.assertEqual(s['open_unresolved'],30)
        self.assertEqual(s['win_rate_pct'],33.3);self.assertAlmostEqual(s['avg_R'],(10*3.4-20)/30,places=1);self.assertEqual(s['active_blockers'][0][1],60)
        self.assertTrue(s['limits'])

class Migration(unittest.TestCase):
    def test_roundtrip_on_synthetic_legacy_db(self):
        import tempfile,shutil,os,importlib,snapshot_store as ss,migrate_to_snapshot_files as m
        d=Path(tempfile.mkdtemp());shutil.copy(Path(m.__file__),d/'migrate_to_snapshot_files.py');shutil.copy(Path(ss.__file__),d/'snapshot_store.py')
        live=d/'quanttrade_evidence.sqlite3';db=sqlite3.connect(live)
        db.execute('CREATE TABLE browser_snapshots(id INTEGER PRIMARY KEY,captured_at_utc TEXT,source TEXT,page_url TEXT,page_title TEXT,completed_bucket_text TEXT,body_text TEXT,tables_json TEXT,screenshot_path TEXT,links_json TEXT,capture_metadata_json TEXT)')
        db.execute('CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT)');db.execute("INSERT INTO architecture_calls VALUES('2026-10-15','h','long','X','{}')")
        db.execute('CREATE TABLE dashboard_row_history(id INTEGER)')
        for i in range(25):
            db.execute('INSERT INTO browser_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?)',(i+1,'2026-10-15T05:%02d:00+00:00'%i,'chartink_dashboard' if i%2 else 'chartink_alerts','u','t','b','body é %d'%i,json.dumps([dict(headers=['a'],rows=[[i]])]),None,'[]','{"k":%d}'%i))
        db.commit();db.close()
        old=os.getcwd();os.chdir(d)
        try:
            sys_path=__import__('sys').path;sys_path.insert(0,str(d))
            for n in ('snapshot_store','migrate_to_snapshot_files'):__import__('sys').modules.pop(n,None)
            mm=importlib.import_module('migrate_to_snapshot_files')
            mm.extract();mm.extract();mm.archive();self.assertTrue(mm.verify(sample=50))   # second extract is a no-op
            a=sqlite3.connect(mm.ARCHIVE);self.assertEqual(a.execute('SELECT COUNT(*) FROM browser_snapshots').fetchone()[0],25)
            self.assertEqual(a.execute('SELECT COUNT(*) FROM architecture_calls').fetchone()[0],1)
            self.assertIsNone(a.execute("SELECT 1 FROM sqlite_master WHERE name='dashboard_row_history'").fetchone())
            mm.fresh();f=sqlite3.connect(mm.FRESH);self.assertEqual(f.execute('SELECT COUNT(*) FROM browser_snapshots').fetchone()[0],0)
            self.assertEqual([r[1] for r in f.execute('PRAGMA table_info(browser_snapshots)')].count('body_text'),0)
            os.utime(mm.LIVE,(0,0));f.close();Path(str(mm.LIVE)+'-wal').write_bytes(b'');Path(str(mm.LIVE)+'-shm').write_bytes(b'x'*32)  # idle WAL-mode leftovers
            mm.swap();self.assertTrue(Path(str(mm.OLD_RENAMED)+'-shm').exists());self.assertFalse(Path(str(mm.LIVE)+'-shm').exists())
            #;self.assertTrue(mm.OLD_RENAMED.exists())
        finally:
            os.chdir(old);sys_path.remove(str(d))
            for n in ('snapshot_store','migrate_to_snapshot_files'):__import__('sys').modules.pop(n,None)
