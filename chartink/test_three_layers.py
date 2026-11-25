import unittest,json,sqlite3,tempfile
from pathlib import Path
from datetime import datetime,timezone
from strategy_layers import columns,catalyst
from position_store import create,sync,connect,daily_quantity,simulations
from architecture_strategy import evaluate

POLICY={'long_minimum_ratio':1.3,'short_maximum_ratio':.7,'minimum_volume_ratio':1.5,'long_participation_ratio':2,'fundamental':{'mode':'annotation','minimum_roce':15,'maximum_debt_equity':1}}
class LayerTests(unittest.TestCase):
    def test_position_since_call_and_independent_captured_quote(self):
        with tempfile.TemporaryDirectory() as root:
            db=sqlite3.connect(str(Path(root)/'quanttrade_evidence.sqlite3'))
            db.execute('CREATE TABLE architecture_calls(session,hash,side,symbol,payload)')
            db.execute('CREATE TABLE dashboard_row_history(symbol,captured_at_utc,columns_json)')
            c=dict(symbol='TEST',side='long',rules_version='v2',session_date='2026-10-14',ltp=100,entry_ltp=98,technical={'daily buy avg qty':10},last_observed_capture='2026-10-14T04:00:00+00:00',quote_stale=True,lifecycle_status='ACTIVE')
            create(root,dict(symbol='TEST',side='long',rules_version='v2',session_date='2026-10-14'),{'long_lifecycle':[c]})
            db.execute('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',('2026-10-14','hash','long','TEST',json.dumps(c)))
            db.execute('INSERT INTO dashboard_row_history VALUES(?,?,?)',('TEST','2026-10-14T04:01:00+00:00',json.dumps({'Ltp':102})))
            db.commit();p=sync(root)[0]
            self.assertEqual(p['ltp'],102);self.assertAlmostEqual(p['return_pct'],2);self.assertAlmostEqual(p['since_call_pct'],(102/98-1)*100);self.assertEqual(p['unrealized_pnl'],20)
            db.execute('INSERT INTO dashboard_row_history VALUES(?,?,?)',('TEST','2026-10-14T04:02:00+00:00',json.dumps({'Ltp':105})))
            db.execute('INSERT INTO dashboard_row_history VALUES(?,?,?)',('TEST','2026-10-14T04:02:00+00:00',json.dumps({'Ltp':106})))
            db.commit();self.assertEqual(sync(root)[0]['ltp'],102);db.close()
    def test_trade_uses_displayed_capture_with_no_capital_or_stop(self):
        with tempfile.TemporaryDirectory() as root:
            db=sqlite3.connect(str(Path(root)/'quanttrade_evidence.sqlite3'));db.execute('CREATE TABLE dashboard_row_history(symbol,captured_at_utc,columns_json)')
            t='2026-10-14T04:00:00+00:00';db.execute('INSERT INTO dashboard_row_history VALUES(?,?,?)',('TEST',t,json.dumps({'Ltp':'100','Daily buy avg qty':'23.75'})));db.commit();db.close()
            c=dict(symbol='TEST',side='long',rules_version='v2',session_date='2026-10-14',ltp=100,technical={'daily buy avg qty':'11.11'},trailing_stop=None,quote_stale=True,lifecycle_status='DATA STALE — REVIEW')
            p=create(root,dict(symbol='TEST',side='long',rules_version='v2',session_date='2026-10-14',quantity_capture_time=t),{'session_valid':False,'long_lifecycle':[c]})
            self.assertEqual(p['quantity'],23.75);self.assertEqual(p['quantity_capture_time'],t)
    def row(self):return {'ltp':100,'vwap':99,'15m vwap':99,'15m supertrend(7,3)':98,'5m close':100,'5m open':99,'1m open':99,'5m buy qty':130,'5m sell qty':100,'vo 20 sma - v/smar':1.5}
    def test_volume_or_ratio_cannot_bypass_direction(self):
        r=self.row();self.assertTrue(columns(r,'long',POLICY)['passed']);r['5m buy qty']=200;r['vo 20 sma - v/smar']=.2;self.assertTrue(columns(r,'long',POLICY)['passed']);r['15m supertrend(7,3)']=101;self.assertFalse(columns(r,'long',POLICY)['passed'])
    def test_missing_zero_and_negative(self):
        r=self.row();r.pop('1m open');self.assertFalse(columns(r,'long',POLICY)['passed']);r=self.row();r['5m sell qty']=0;self.assertIsNone(columns(r,'long',POLICY)['executed_ratio']);r['5m sell qty']=-1;self.assertFalse(columns(r,'long',POLICY)['passed'])
    def test_short_symmetric(self):
        r=self.row();r.update({'vwap':101,'15m vwap':101,'15m supertrend(7,3)':102,'5m open':101,'1m open':101,'5m buy qty':70});self.assertTrue(columns(r,'short',POLICY)['passed']);r['vo 20 sma - v/smar']=1.4;self.assertFalse(columns(r,'short',POLICY)['passed'])
    def test_engine_admission_uses_column_filter(self):
        config=json.loads(Path(__file__).with_name('rules_grouped_v5_research.json').read_text());r=self.row();r.update({'symbol':'TEST','15m vwap':99.5,'15m avg true range':.2,'prev 15m high':100})
        families=['VOLUME BLAST DETECTOR','BREAKOUT DETECTOR'];seq=[{'family':f,'observed_at':'2026-10-14T03:50:00+00:00'} for f in families]
        call,reason=evaluate(r,families,'long',config,seq,'2026-10-14T03:55:00+00:00');self.assertIsNone(reason);self.assertTrue(call['layers']['columns']['passed'])
        r['1m open']=101;call,reason=evaluate(r,families,'long',config,seq,'2026-10-14T03:55:00+00:00');self.assertIsNone(call);self.assertIn('LTP vs 1m Open',reason)
    def test_news_timestamp_symbol_and_direction(self):
        a={'headline':'TEST profit falls after investigation','url':'https://www.moneycontrol.com/news/business/test.html','published_at':'2026-10-14T04:00:00+00:00','captured_at':'2026-10-14T04:01:00+00:00'};t='2026-10-14T04:02:00+00:00';p={'expiry_hours':24}
        self.assertFalse(catalyst('TEST','long',[a],t,p)['passed']);self.assertTrue(catalyst('OTHER','long',[a],t,p)['passed']);self.assertTrue(catalyst('TEST','short',[a],t,p)['passed']);a['published_at']=None;self.assertEqual(catalyst('TEST','long',[a],t,p)['status'],'UNKNOWN')
    def test_server_exit_is_immutable(self):
        with tempfile.TemporaryDirectory() as root:
            now=datetime.now(timezone.utc).isoformat();call=dict(symbol='TEST',side='short',rules_version='v2',session_date='2026-10-14',config_hash='hash',ltp=100,technical={'daily buy avg qty':'10.25'},trailing_stop=None,lifecycle_status='ACTIVE',quote_stale=False)
            report={'captured_at_utc':now,'session_valid':True,'short_lifecycle':[call]};p=create(root,{'symbol':'TEST','side':'short','rules_version':'v2','session_date':'2026-10-14'},report);self.assertEqual(create(root,{'symbol':'TEST','side':'short','rules_version':'v2','session_date':'2026-10-14'},report)['id'],p['id'])
            db=sqlite3.connect(str(Path(root)/'quanttrade_evidence.sqlite3'));db.execute('create table architecture_calls(session,hash,side,symbol,payload)');call.update(return_frozen=True,exit_signal_time=datetime.now(timezone.utc).isoformat(),exit_signal_ltp=98,ltp=98);db.execute('insert into architecture_calls values(?,?,?,?,?)',('2026-10-14','hash','short','TEST',json.dumps(call)));db.commit();self.assertEqual(sync(root)[0]['overall_pnl'],20.5)
            call.update(ltp=95,exit_signal_ltp=95);db.execute('update architecture_calls set payload=?',(json.dumps(call),));db.commit();self.assertEqual(sync(root)[0]['overall_pnl'],20.5);db.close()
    def test_daily_average_and_untraded_card_freeze(self):
        self.assertEqual(daily_quantity('.',{'technical':{'daily buy avg qty':'37.69'}}),37.69)
        with self.assertRaises(ValueError):daily_quantity('.',{'technical':{'daily buy avg qty':'0'}})
        with tempfile.TemporaryDirectory() as root:
            db=sqlite3.connect(str(Path(root)/'quanttrade_evidence.sqlite3'));db.execute('create table architecture_calls(payload)')
            c={'session_date':'2026-10-14','rules_version':'v2','side':'short','symbol':'UNTRADED','entry_ltp':100,'initial_stop':None,'technical':{'daily buy avg qty':'10.25'},'ltp':99,'return_frozen':False};db.execute('insert into architecture_calls values(?)',(json.dumps(c),));db.commit();self.assertEqual(simulations(root)[0]['quantity'],10.25)
            c.update(ltp=98,return_frozen=True,exit_signal_ltp=98,exit_signal_time='2026-10-14T05:00:00+00:00');db.execute('update architecture_calls set payload=?',(json.dumps(c),));db.commit();p=simulations(root)[0];self.assertEqual(p['booked_pnl'],20.5)
            c.update(ltp=95,exit_signal_ltp=95);db.execute('update architecture_calls set payload=?',(json.dumps(c),));db.commit();p=simulations(root)[0];self.assertEqual(p['booked_pnl'],20.5);self.assertAlmostEqual(p['post_exit_pct'],(1-95/98)*100);db.close()

if __name__=='__main__':unittest.main()
