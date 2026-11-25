import unittest,json,sqlite3
from pathlib import Path
from datetime import datetime
from alert_first_strategy import confluences,evaluate,run,history_coverage

class AlertFirstTests(unittest.TestCase):
    def v20_config(self):return json.loads(Path(__file__).with_name('rules.json').read_text())
    def legacy(self,modern):
        """v19.x behaviour: v20 switches off (strict layers, wick exits, liquidity, cover veto)."""
        c=self.v20_config();c['modern_gates']['enabled']=modern;c['alert_first']['strict_layers']=False;c['alert_first']['cover_exit_veto']=False
        c['architecture']['wick_exits']=False;c['universe']['liquidity']['enabled']=False;return c
    def config(self):return self.legacy(False)  # v19.11 behaviour under test
    def modern_config(self):return self.legacy(True)  # v19.12 behaviour under test
    def modern_row(self,**kw):
        r=self.row();r.update({'vo 20 sma - v/smar':3.1,'rsi':64,'5m open':98.9});r.update(kw);return r
    def event(self,f,t='2026-10-14T03:50:00+00:00'):
        return dict(family=f,observed_at=t,first_captured=t)
    def row(self):return {'symbol':'TEST','ltp':100,'vwap':99,'15m vwap':99,'15m supertrend(7,3)':98,'5m close':100,'5m open':99,'1m open':99,'1m buy orders quantity':60,'1m sell order quantity':40,'5m buy/sell qty ratio':1.3,'vo 20 sma - v/smar':1,'5m low':99,'5m high':100,'daily buy avg qty':12.5,'15m avg true range':.2,'prev 15m high':100}
    def bucket(self,side='long'):
        names=['BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY'] if side=='long' else ['RISK-OFF / LONG EXIT STATE','EXHAUSTION + SELLER DOMINANCE DETECTOR']
        return confluences([self.event(f) for f in names],side,self.config(),'2026-10-14T03:55:00+00:00')[0]
    def test_no_rolling_time_confluence_or_label_count(self):
        events=[self.event('BREAKOUT DETECTOR'),self.event('EARLY MOMENTUM DISCOVERY','2026-10-14T03:55:00+00:00')]
        self.assertEqual(confluences(events,'long',self.config(),'2026-10-14T04:00:00+00:00'),[])
        self.assertEqual(confluences([self.event('BREAKOUT DETECTOR'),self.event('TOP GAINER DETECTOR')],'long',self.config(),'2026-10-14T04:00:00+00:00'),[])
    def test_bucket_completion_and_future_capture(self):
        events=[self.event('BREAKOUT DETECTOR','2026-10-14T03:51:00+00:00'),self.event('EARLY MOMENTUM DISCOVERY','2026-10-14T03:54:00+00:00')]
        self.assertFalse(confluences(events,'long',self.config(),'2026-10-14T03:54:59+00:00'));self.assertEqual(len(confluences(events,'long',self.config(),'2026-10-14T03:55:00+00:00')),1)
        events[0]['first_captured']='2026-10-14T04:00:00+00:00';self.assertFalse(confluences(events,'long',self.config(),'2026-10-14T03:55:00+00:00'))
    def test_two_of_three_and_60_40_boundary(self):
        r=self.row();r['1m buy orders quantity']=59;r['1m sell order quantity']=41
        e=evaluate(r,self.bucket(),'long',self.config(),'2026-10-14T04:00:00+00:00');self.assertEqual(e['groups']['FLOW'],'FAIL');self.assertTrue(e['confirmed'])
        r['5m buy/sell qty ratio']=1;self.assertFalse(evaluate(r,self.bucket(),'long',self.config(),'2026-10-14T04:00:00+00:00')['confirmed'])
    def test_no_15m_before_0930(self):
        r=self.row();r['15m vwap']=110;r['15m supertrend(7,3)']=120
        early=evaluate(r,self.bucket(),'long',self.config(),'2026-10-14T03:55:00+00:00');self.assertTrue(early['confirmed']);self.assertTrue(early['early_15m_excluded'])
        late=evaluate(r,self.bucket(),'long',self.config(),'2026-10-14T04:00:00+00:00');self.assertEqual(late['classification'],'REJECT')
    def test_missing_row_watch_and_visible_false_reject(self):
        self.assertEqual(evaluate({},self.bucket(),'long',self.config(),'2026-10-14T04:00:00+00:00')['classification'],'LONG WATCHLIST DIAMOND')
        self.assertEqual(evaluate({'ltp':90,'vwap':100},self.bucket(),'long',self.config(),'2026-10-14T04:00:00+00:00')['classification'],'REJECT')
    def test_short_support_not_primary_and_mast_conflict(self):
        b=confluences([self.event('RISK-OFF / LONG EXIT STATE'),self.event('TOP LOSER DETECTOR')],'short',self.config(),'2026-10-14T04:00:00+00:00')[0];self.assertEqual(b['primary_count'],1);self.assertTrue(b['support_path'])
        self.assertEqual(evaluate(self.row(),self.bucket(),'long',self.config(),'2026-10-14T04:00:00+00:00',['SCANNER GROUP B — FRESH WEEKLY BEAR CROSS'])['classification'],'REJECT')
    def test_modern_gates_pass_and_each_required_gate_blocks(self):
        c=self.modern_config();now='2026-10-14T04:00:00+00:00'
        ok=evaluate(self.modern_row(),self.bucket(),'long',c,now)
        self.assertTrue(ok['confirmed'],ok['modern_gates']);self.assertEqual(ok['modern_gates']['gates']['ORDER_BLOCK_LIQUIDITY_SWEEP'],'NOT_IMPLEMENTED')
        for field,value,gate in [('vo 20 sma - v/smar',2.5,'VOLUME_SPIKE'),('rsi',60,'RSI_MOMENTUM')]:  # strict > thresholds
            e=evaluate(self.modern_row(**{field:value}),self.bucket(),'long',c,now)
            self.assertFalse(e['confirmed']);self.assertEqual(e['modern_gates']['failed'],[gate]);self.assertEqual(e['classification'],'LONG WATCHLIST DIAMOND')
        missing=self.modern_row();del missing['rsi'];e=evaluate(missing,self.bucket(),'long',c,now)
        self.assertEqual(e['modern_gates']['gates']['RSI_MOMENTUM'],'NOT AVAILABLE');self.assertFalse(e['confirmed'])
    def test_vwap_pinch_or_reclaim(self):
        c=self.modern_config();now='2026-10-14T04:00:00+00:00'
        far=self.modern_row(**{'5m open':100.5,'vwap':95,'15m vwap':95})  # open above VWAP (no reclaim), 5 ATR away (no pinch)
        self.assertEqual(evaluate(far,self.bucket(),'long',c,now)['modern_gates']['gates']['VWAP_PINCH_RECLAIM'],'FAIL')
        pinch=self.modern_row(**{'5m open':100.5,'vwap':99.95,'15m vwap':99.95})  # 0.05 <= 0.5*0.2, trade side
        self.assertEqual(evaluate(pinch,self.bucket(),'long',c,now)['modern_gates']['gates']['VWAP_PINCH_RECLAIM'],'PASS')
        below=self.modern_row(**{'vwap':100.1,'15m vwap':99})  # wrong side of VWAP can never pinch or reclaim
        self.assertEqual(evaluate(below,self.bucket(),'long',c,now)['classification'],'REJECT')
    def test_short_mirror_and_open_calls_ignore_entry_only_gates(self):
        c=self.modern_config();now='2026-10-14T04:00:00+00:00'
        row=dict(self.row());row.update({'ltp':100,'vwap':101,'15m vwap':101,'15m supertrend(7,3)':102,'5m close':100,'5m open':101.1,'1m open':101,'1m buy orders quantity':40,'1m sell order quantity':60,'5m buy/sell qty ratio':.6,'vo 20 sma - v/smar':3,'5m low':100,'5m high':101})
        e=evaluate(row,self.bucket('short'),'short',c,now);self.assertTrue(e['confirmed'],e['modern_gates']);self.assertEqual(e['modern_gates']['required'],['VWAP_PINCH_RECLAIM','VOLUME_SPIKE'])
        weak=self.modern_row(**{'vo 20 sma - v/smar':1,'5m buy/sell qty ratio':1.5});e=evaluate(weak,self.bucket(),'long',c,now)
        self.assertFalse(e['confirmed']);self.assertTrue(e['confirmed_core'])
    def test_persistent_early_discovery_retained(self):
        events=[self.event(f,t) for f in ['BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY'] for t in ['2026-10-14T03:50:00+00:00','2026-10-14T04:00:00+00:00']]
        self.assertEqual(len(confluences(events,'long',self.config(),'2026-10-14T08:00:00+00:00')),2)

    def test_coverage_capped_wrong_date_and_missing_are_unknown(self):
        db=sqlite3.connect(':memory:')
        self.assertFalse(history_coverage(db,'2026-10-14T04:00:00+00:00')['complete'])
        db.execute('CREATE TABLE browser_snapshots(source TEXT,captured_at_utc TEXT,capture_metadata_json TEXT)')
        base=dict(day_selected=True,verified_date='2026-10-14',pagination_complete=True,source_capped=False,symbol_lists_truncated=False)
        for change,expected in [({},True),({'source_capped':True},False),({'symbol_lists_truncated':True},False),({'verified_date':'2026-10-13'},False)]:
            db.execute('DELETE FROM browser_snapshots');db.execute('INSERT INTO browser_snapshots VALUES(?,?,?)',('chartink_alerts','2026-10-14T03:59:00+00:00',json.dumps(dict(base,**change))))
            self.assertEqual(history_coverage(db,'2026-10-14T04:00:00+00:00')['complete'],expected)

    def coverage_db(self,meta=None,captured='2026-10-14T03:59:00+00:00'):
        db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE browser_snapshots(id INTEGER PRIMARY KEY,source TEXT,captured_at_utc TEXT,tables_json TEXT,capture_metadata_json TEXT)')
        base=dict(reader='direct-url-incremental-v2',day_selected=True,verified_date='2026-10-14',continuity=True,symbol_lists_truncated=True)
        db.execute('INSERT INTO browser_snapshots(source,captured_at_utc,tables_json,capture_metadata_json) VALUES(?,?,?,?)',('chartink_alerts',captured,'[]',json.dumps(dict(base,**(meta or {})))))
        db.execute('CREATE TABLE captured_alert_rows(session TEXT,family TEXT,triggered TEXT,first_captured TEXT,declared_count INTEGER,enumerated_count INTEGER,symbols_json TEXT)')
        return db
    def add_row(self,db,family,symbols,declared=None,t='2026-10-14T03:50:00+00:00'):
        db.execute('INSERT INTO captured_alert_rows VALUES(?,?,?,?,?,?,?)',('2026-10-14',family,t,t,declared or len(symbols),len(symbols),json.dumps(symbols)))
    def test_incremental_reader_continuity_and_freshness(self):
        observed='2026-10-14T04:00:00+00:00'
        self.assertTrue(history_coverage(self.coverage_db(),observed)['complete'])
        self.assertFalse(history_coverage(self.coverage_db({'continuity':False}),observed)['complete'])
        self.assertFalse(history_coverage(self.coverage_db(captured='2026-10-14T03:55:00+00:00'),observed)['complete'])
    def test_truncation_only_matters_for_candidate_opposing_families(self):
        observed='2026-10-14T04:00:00+00:00';c=self.config();b=self.bucket()
        db=self.coverage_db();self.add_row(db,'TOP LOSER DETECTOR',['OTHER'],declared=1700)
        self.assertTrue(history_coverage(db,observed,'TEST','long',b,c)['complete'])
        self.add_row(db,'RISK-OFF / LONG EXIT STATE',['OTHER'])
        self.assertTrue(history_coverage(db,observed,'TEST','long',b,c)['complete'])
        db=self.coverage_db();self.add_row(db,'RISK-OFF / LONG EXIT STATE',['OTHER'],declared=300)
        result=history_coverage(db,observed,'TEST','long',b,c)
        self.assertFalse(result['complete']);self.assertEqual(result['truncated_opposing_families'],['RISK-OFF / LONG EXIT STATE'])
    def test_short_conflict_needs_two_bullish_so_one_truncated_list_is_harmless(self):
        observed='2026-10-14T04:00:00+00:00';c=self.config();b=self.bucket('short')
        db=self.coverage_db();self.add_row(db,'VOLUME BLAST DETECTOR',['OTHER'],declared=312)
        self.assertTrue(history_coverage(db,observed,'TEST','short',b,c)['complete'])
        self.add_row(db,'BREAKOUT DETECTOR',['TEST'])
        self.assertFalse(history_coverage(db,observed,'TEST','short',b,c)['complete'])
    def test_alert_ledger_ingests_every_unprocessed_snapshot(self):
        from captured_streams import alerts
        db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE browser_snapshots(id INTEGER PRIMARY KEY,source TEXT,captured_at_utc TEXT,tables_json TEXT)')
        headers=['ALERT NAME','TRIGGERED AT','COUNT','STOCKS']
        for minute in range(5):
            row=['Alert for BREAKOUT DETECTOR','Wed, Oct 14, 2026 09:%02d AM'%(20+minute),'1','SYM%d'%minute]
            db.execute('INSERT INTO browser_snapshots(source,captured_at_utc,tables_json) VALUES(?,?,?)',('chartink_alerts','2026-10-14T04:%02d:00+00:00'%(minute),json.dumps([dict(headers=headers,rows=[row])])))
        self.assertEqual(sorted(alerts(db,'2026-10-14T04:10:00+00:00',self.config())),['SYM%d'%i for i in range(5)])
        self.assertEqual(db.execute('SELECT COUNT(*) FROM captured_alert_rows').fetchone()[0],5)

    def run_db(self,symbol,trigger):
        db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE browser_snapshots(id INTEGER PRIMARY KEY,source TEXT,captured_at_utc TEXT,tables_json TEXT,capture_metadata_json TEXT,links_json TEXT)')
        headers=['ALERT NAME','TRIGGERED AT','COUNT','STOCKS']
        rows=[['Alert for '+f,trigger,'1',symbol] for f in ('BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY')]
        meta=dict(reader='direct-url-incremental-v2',day_selected=True,verified_date='2026-10-14',continuity=True)
        db.execute('INSERT INTO browser_snapshots(source,captured_at_utc,tables_json,capture_metadata_json,links_json) VALUES(?,?,?,?,?)',('chartink_alerts','2026-10-14T06:59:30+00:00',json.dumps([dict(headers=headers,rows=rows)]),json.dumps(meta),'[]'))
        return db
    def run_once(self,symbol,trigger):
        r=self.row();r['5m low']=99.5
        widgets={'BREAKOUT DETECTOR':{symbol:dict(r,symbol=symbol)}}
        now=datetime.fromisoformat('2026-10-14T07:00:00+00:00')
        return run(self.run_db(symbol,trigger),widgets,'2026-10-14T07:00:00+00:00','14th Oct, 12:28pm',self.config(),now)
    def test_new_call_needs_recent_confluence_and_listed_stock(self):
        calls,diagnostics,_,_=self.run_once('TEST','Wed, Oct 14, 2026 12:25 PM')
        self.assertEqual([c['symbol'] for c in calls],['TEST'])
        calls,diagnostics,_,_=self.run_once('TEST','Wed, Oct 14, 2026 12:05 PM')
        self.assertEqual(calls,[]);self.assertIn('CONFLUENCE_TOO_OLD',diagnostics[0]['blockers'])
        calls,diagnostics,_,_=self.run_once('LIQUIDSHRI','Wed, Oct 14, 2026 12:25 PM')
        self.assertEqual(calls,[]);self.assertIn('UNIVERSE_EXCLUDED',diagnostics[0]['blockers'])

    def test_labels_never_change_rank(self):
        b=self.bucket();one=evaluate(self.row(),b,'long',self.config(),'2026-10-14T04:00:00+00:00')
        b['families']+=['TOP GAINER DETECTOR','TOP LOSER DETECTOR']
        two=evaluate(self.row(),b,'long',self.config(),'2026-10-14T04:00:00+00:00')
        self.assertEqual(one['score'],two['score']);self.assertEqual(two['primary_count'],2)

if __name__=='__main__':unittest.main()
