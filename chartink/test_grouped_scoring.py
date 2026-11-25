import json,sqlite3,unittest
from datetime import datetime
from pathlib import Path
from grouped_scoring import score
from captured_streams import alerts,context

class GroupTests(unittest.TestCase):
    def test_rule_reset_continues_prior_exit_policy_without_old_admissions(self):
        from architecture_strategy import run
        db=self.db();db.execute('CREATE TABLE dashboard_row_history(symbol,scanner_family,captured_at_utc)')
        db.execute('CREATE TABLE architecture_configs(hash TEXT PRIMARY KEY,config_json TEXT)')
        db.execute('CREATE TABLE architecture_calls(session,hash,side,symbol,payload,PRIMARY KEY(session,hash,side,symbol))')
        config=self.config();old=dict(config,version='old')
        db.execute('INSERT INTO architecture_configs VALUES(?,?)',('old-hash',json.dumps(old)))
        call=dict(symbol='TEST',side='long',session_date='2026-10-14',rules_version='old',entry_ltp=100,trailing_stop=98,trailing_history=[],mfe_pct=0,mae_pct=0,ltp=100,return_frozen=False,last_observed_capture='2026-10-14T03:50:00+00:00',exit_families=[])
        db.execute('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',('2026-10-14','old-hash','long','TEST',json.dumps(call)))
        observed='2026-10-14T03:55:00+00:00'
        calls,_,_=run(db,{'BREAKOUT DETECTOR':{'TEST':{'ltp':97}}},observed,'14th Oct, 9:25am',config,now=datetime.fromisoformat(observed))
        self.assertEqual(calls,[])
        frozen=json.loads(db.execute("SELECT payload FROM architecture_calls WHERE hash='old-hash'").fetchone()[0]);self.assertTrue(frozen['return_frozen']);self.assertEqual(frozen['exit_signal_ltp'],97);db.close()
    def config(self):return json.loads(Path(__file__).with_name('rules_grouped_v5_research.json').read_text())
    def row(self):return {'ltp':100,'vwap':99,'15m vwap':99,'15m supertrend(7,3)':98,'5m close':100,'5m open':99,'1m open':99,'5m buy qty':200,'5m sell qty':100,'vo 20 sma - v/smar':1.5,'ttm eps':2,'as roce':20,'as debt/equity':.5,'ema 20':98,'ema 50':97}
    def test_all_groups_and_missing_required(self):
        r=self.row();s=score(r,['VOLUME BLAST DETECTOR','BREAKOUT DETECTOR'],'long',self.config());self.assertEqual(s['score'],100);self.assertEqual(s['groups_won'],7)
        del r['1m open'];s=score(r,['VOLUME BLAST DETECTOR','BREAKOUT DETECTOR'],'long',self.config());self.assertFalse(s['passed']);self.assertIn('Intraday momentum',s['required_failed'])
    def test_optional_quality_and_volume_or(self):
        r=self.row();r['ttm eps']=-1;r['vo 20 sma - v/smar']=.1;s=score(r,['VOLUME BLAST DETECTOR','BREAKOUT DETECTOR'],'long',self.config());self.assertTrue(s['passed']);self.assertEqual(s['score'],95)
        r['5m sell qty']=0;self.assertFalse(score(r,['VOLUME BLAST DETECTOR','BREAKOUT DETECTOR'],'long',self.config())['passed'])
    def test_short_symmetry(self):
        r=self.row();r.update({'vwap':101,'15m vwap':101,'15m supertrend(7,3)':102,'5m open':101,'1m open':101,'5m buy qty':70,'ema 20':101,'ema 50':102})
        self.assertEqual(score(r,['VOLUME BLAST DETECTOR','TOP LOSER DETECTOR'],'short',self.config())['score'],100)
        r['vo 20 sma - v/smar']=.1;self.assertFalse(score(r,['VOLUME BLAST DETECTOR','TOP LOSER DETECTOR'],'short',self.config())['passed'])
    def test_short_numeric_volume_without_long_discovery_membership(self):
        from architecture_strategy import evaluate
        r=self.row();r.update({'symbol':'TEST','vwap':101,'15m vwap':100.5,'15m supertrend(7,3)':102,'5m open':101,'1m open':101,'5m buy qty':70,'ema 20':101,'ema 50':102,'15m avg true range':.2,'prev 15m low':100})
        family='TOP LOSER DETECTOR';c,reason=evaluate(r,[family],'short',self.config(),[dict(family=family,observed_at='2026-10-14T03:50:00+00:00')],'2026-10-14T03:55:00+00:00');self.assertIsNone(reason);self.assertTrue(c['group_scoring']['passed'])
    def db(self):
        db=sqlite3.connect(':memory:');db.execute('CREATE TABLE browser_snapshots(id INTEGER,captured_at_utc,source,page_url,body_text,tables_json,links_json)');return db
    def test_alert_baseline_persistence_no_future_and_truncation(self):
        db=self.db();table={'headers':['ALERT NAME','TRIGGERED AT','COUNT','STOCKS'],'rows':[['Alert for VOLUME BLAST DETECTOR','Wed, Oct 14, 2026 09:20 AM','10','TEST'],['Alert for BREAKOUT DETECTOR','Wed, Oct 14, 2026 10:20 AM','1','FUTURE']]}
        db.execute('INSERT INTO browser_snapshots VALUES(1,?,?,?,?,?,?)',('2026-10-14T03:51:00+00:00','chartink_alerts','https://chartink.com/alert_triggers','',json.dumps([table]),'[]'))
        a=alerts(db,'2026-10-14T03:52:00+00:00',self.config());self.assertTrue(a['TEST'][0]['recent']);self.assertFalse(a['TEST'][0]['membership_complete']);self.assertNotIn('FUTURE',a)
        self.assertFalse(alerts(db,'2026-10-14T04:10:00+00:00',self.config())['TEST'][0]['recent']);db.close()
    def test_moneycontrol_source_mapping(self):
        db=self.db();db.execute('INSERT INTO browser_snapshots VALUES(1,?,?,?,?,?,?)',('2026-10-14T04:00:00+00:00','moneycontrol_market','https://www.moneycontrol.com/stocksmarketsindia','NIFTY 50\n22703.55\n-18.4(-0.08%)','[]','[]'))
        db.execute('INSERT INTO browser_snapshots VALUES(2,?,?,?,?,?,?)',('2026-10-14T04:00:00+00:00','moneycontrol_sector','https://www.moneycontrol.com/markets/technicals/sector-trends','Software\n293 Companies\nBearish\n59\n34\n106','[]','[]'))
        c=context(db,'2026-10-14T04:01:00+00:00');self.assertEqual(c['market']['indices'][0]['change'],-.08);self.assertEqual(c['sector']['trends'][0]['stance'],'Bearish');self.assertEqual(c['market']['breadth'],{});self.assertFalse(c['broker']['axis_orders']['available']);db.close()

if __name__=='__main__':unittest.main()
