import json,sqlite3,unittest
from datetime import datetime
from pathlib import Path
from alert_first_strategy import exit_alert_step,run

E0='2026-10-16T05:06:00+00:00'
def call(side='long'):
    return dict(symbol='X',side=side,entry_ltp=100.0,entry_time=E0,exit_families=['RISK-OFF / LONG EXIT STATE'] if side=='long' else ['SHORT EXIT (COVER EXIT)'],return_frozen=False,trailing_stop=95)
def ev(f,t,fc=None):return dict(family=f,observed_at=t,first_captured=fc or t)

class Step(unittest.TestCase):
    def test_long_alert_books_at_post_alert_quote(self):
        c,h=exit_alert_step(call(),101.5,'2026-10-16T05:11:30+00:00',[ev('RISK-OFF / LONG EXIT STATE','2026-10-16T05:10:00+00:00','2026-10-16T05:11:20+00:00')])
        self.assertTrue(h and c['return_frozen']);self.assertEqual(c['exit_signal_ltp'],101.5);self.assertAlmostEqual(c['gain_since_entry_pct'],1.5)
        self.assertIn('EXIT ALERT RISK-OFF',c['lifecycle_status']);a=c['exit_alert']
        self.assertEqual((a['triggered'],a['first_captured'],a['processed_at']),('2026-10-16T05:10:00+00:00','2026-10-16T05:11:20+00:00','2026-10-16T05:11:30+00:00'))
    def test_short_cover_exit_and_sign(self):
        c,_=exit_alert_step(call('short'),98.0,'2026-10-16T05:11:30+00:00',[ev('SHORT EXIT (COVER EXIT)','2026-10-16T05:10:00+00:00')])
        self.assertTrue(c['return_frozen']);self.assertAlmostEqual(c['gain_since_entry_pct'],2.0)
    def test_pre_entry_alert_ignored(self):
        c,h=exit_alert_step(call(),101,'2026-10-16T05:11:30+00:00',[ev('RISK-OFF / LONG EXIT STATE','2026-10-16T05:05:00+00:00')])
        self.assertFalse(h);self.assertFalse(c['return_frozen'])
    def test_wrong_direction_family_ignored(self):
        c,h=exit_alert_step(call(),101,'2026-10-16T05:11:30+00:00',[ev('SHORT EXIT (COVER EXIT)','2026-10-16T05:10:00+00:00')]);self.assertFalse(h)
    def test_not_yet_captured_is_future(self):
        c,h=exit_alert_step(call(),101,'2026-10-16T05:11:30+00:00',[ev('RISK-OFF / LONG EXIT STATE','2026-10-16T05:10:00+00:00','2026-10-16T05:12:00+00:00')]);self.assertFalse(h)
    def test_no_quote_pending_then_books_first_usable_quote(self):
        a=[ev('RISK-OFF / LONG EXIT STATE','2026-10-16T05:10:00+00:00')]
        c,h=exit_alert_step(call(),None,'2026-10-16T05:11:30+00:00',a)
        self.assertTrue(h);self.assertFalse(c['return_frozen']);self.assertIn('EXIT PENDING QUOTE',c['lifecycle_status']);self.assertIn('no usable post-alert quote',c['exit_pending_reason'])
        c2,_=exit_alert_step(c,99.0,'2026-10-16T05:13:30+00:00',a)
        self.assertTrue(c2['return_frozen']);self.assertEqual(c2['exit_signal_time'],'2026-10-16T05:13:30+00:00');self.assertEqual(c2['exit_alert']['triggered'],'2026-10-16T05:10:00+00:00')
    def test_dedup_and_frozen_immutable(self):
        a=[ev('RISK-OFF / LONG EXIT STATE','2026-10-16T05:10:00+00:00'),ev('RISK-OFF / LONG EXIT STATE','2026-10-16T05:15:00+00:00')]
        c,_=exit_alert_step(call(),101,'2026-10-16T05:11:30+00:00',a);c2,h=exit_alert_step(c,90,'2026-10-16T05:16:30+00:00',a)
        self.assertFalse(h);self.assertEqual(c2['exit_signal_ltp'],101);self.assertEqual(c2['exit_alert']['triggered'],'2026-10-16T05:10:00+00:00')

    def test_earlier_time_exit_pending_not_relabelled(self):
        c=dict(call(),lifecycle_status='EXIT PENDING — NO QUOTE AT TIME EXIT',exit_pending_since='2026-10-16T09:50:00+00:00')
        c2,h=exit_alert_step(c,None,'2026-10-16T09:53:00+00:00',[ev('RISK-OFF / LONG EXIT STATE','2026-10-16T09:52:00+00:00')])
        self.assertFalse(h);self.assertNotIn('exit_alert',c2);self.assertEqual(c2['lifecycle_status'],'EXIT PENDING — NO QUOTE AT TIME EXIT')

class Engine(unittest.TestCase):
    """Full run(): a call opened earlier exits on a later Risk-Off alert even though it is no longer on any scanner widget."""
    def setUp(self):
        self.cfg=json.loads(Path(__file__).with_name('rules.json').read_text())
        db=self.db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE browser_snapshots(id INTEGER PRIMARY KEY,source TEXT,captured_at_utc TEXT,tables_json TEXT,capture_metadata_json TEXT,links_json TEXT)')
    def snap(self,cap,rows):
        h=['ALERT NAME','TRIGGERED AT','COUNT','STOCKS'];meta=dict(reader='x',day_selected=True,verified_date='2026-10-16',continuity=True)
        self.db.execute('INSERT INTO browser_snapshots(source,captured_at_utc,tables_json,capture_metadata_json,links_json) VALUES(?,?,?,?,?)',('chartink_alerts',cap,json.dumps([dict(headers=h,rows=rows)]),json.dumps(meta),'[]'))
    def row(self,ltp):return {'symbol':'GOODCO','ltp':ltp,'vwap':99.5,'15m vwap':99.4,'15m supertrend(7,3)':90,'5m close':ltp,'5m open':99.5,'1m open':99.5,'1m buy orders quantity':60,'1m sell order quantity':40,'5m buy/sell qty ratio':1.5,'vo 20 sma - v/smar':3,'5m low':99.5,'5m high':100,'daily volume':3000000,'15m avg true range':.2,'prev 15m high':100,'daily buy avg qty':10}
    def go(self,obs,widgets):
        return run(self.db,widgets,obs,'16th Oct, '+datetime.fromisoformat(obs).astimezone(__import__('zoneinfo').ZoneInfo('Asia/Kolkata')).strftime('%-I:%M%p').lower(),self.cfg,datetime.fromisoformat(obs))
    def test_alert_exit_end_to_end(self):
        self.snap('2026-10-16T04:59:30+00:00',[['Alert for '+f,'Fri, Oct 16, 2026 10:25 AM','1','GOODCO'] for f in ('BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR')])
        calls,_,_,_=self.go('2026-10-16T05:00:00+00:00',{'BREAKOUT DETECTOR':{'GOODCO':self.row(100)}})
        self.assertEqual([c['symbol'] for c in calls],['GOODCO'])
        self.snap('2026-10-16T05:05:40+00:00',[['Alert for 🔴 RISK-OFF / LONG EXIT STATE','Fri, Oct 16, 2026 10:35 AM','1','GOODCO']])
        # stock no longer on any widget -> no quote -> EXIT PENDING QUOTE (not a stop wait, not a fill)
        calls,_,_,_=self.go('2026-10-16T05:06:00+00:00',{})
        c=calls[0];self.assertFalse(c['return_frozen']);self.assertIn('EXIT PENDING QUOTE',c['lifecycle_status'])
        calls,_,_,_=self.go('2026-10-16T05:07:00+00:00',{'TOP GAINER DETECTOR':{'GOODCO':self.row(100.4)}})
        c=calls[0];self.assertTrue(c['return_frozen']);self.assertEqual(c['exit_signal_ltp'],100.4);self.assertIn('EXIT ALERT',c['lifecycle_status'])
        n=self.db.execute("SELECT COUNT(*) FROM architecture_events WHERE kind='EXIT'").fetchone()[0];self.assertEqual(n,1)
        calls,_,_,_=self.go('2026-10-16T05:08:00+00:00',{'TOP GAINER DETECTOR':{'GOODCO':self.row(90)}})
        self.assertEqual(calls[0]['exit_signal_ltp'],100.4);self.assertLess(calls[0]['after_exit_pct'],0)
if __name__=='__main__':unittest.main()
