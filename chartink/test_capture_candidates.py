import sqlite3,tempfile,unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
import quanttrade_playwright as qp
from playwright.sync_api import Error as PlaywrightError

RULES={'strategy_engine':'alert_first_v19'}
DASH_TABLE=dict(number=0,scanner_name='BREAKOUT DETECTOR',headers=['Sr.','Stock Name','Symbol','LTP'],
                rows=[['1','Open One','OPEN1','101.5'],['2','Other','OTHER','55'],['3','Open Two','OPEN2','20']])

class Locator:
    def __init__(self,body=None,tables=None,error=None):self.body,self.tables,self.error=body,tables,error
    def inner_text(self,timeout=None):
        if self.error:raise self.error
        return self.body
    def evaluate_all(self,script,arg=None):
        if self.error:raise self.error
        return [dict(t,rows=[list(r) for r in t['rows']]) for t in self.tables]

class Page:
    def __init__(self,url,tables=(),error=None):self.url,self._tables,self._error=url,list(tables),error
    def locator(self,selector):return Locator('body',self._tables,self._error)
    def title(self):return 'fake'

class CaptureCycle(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();db=Path(self.tmp.name)/'evidence.sqlite3'
        con=sqlite3.connect(db);con.execute('CREATE TABLE architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT NOT NULL,PRIMARY KEY(session,hash,side,symbol))')
        today=datetime.now(qp.IST).date().isoformat()
        con.executemany('INSERT INTO architecture_calls VALUES(?,?,?,?,?)',[(today,'h','long','OPEN1','{}'),(today,'h','short','open2','{}'),('2000-01-01','h','long','OTHER','{}')])
        con.commit();con.close()
        self.saved=[]
        for p in (mock.patch.object(qp,'DATABASE',db),mock.patch.object(qp,'save_snapshot',self.saved.append)):p.start();self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
    def dashboard(self):return Page('https://chartink.com/dashboard/429885',[DASH_TABLE])
    def saved_dashboard(self):
        item,=[i for i in self.saved if i['source']=='chartink_dashboard'];return item,{r[2] for r in item['tables'][0]['rows']}

    def test_failed_alert_snapshot_keeps_open_call_rows(self):
        alert=Page('https://chartink.com/alert_triggers/all',error=PlaywrightError('Timeout 15000ms exceeded'))
        qp.capture_cycle([('chartink_alerts',alert),('chartink_dashboard',self.dashboard())],RULES)
        item,symbols=self.saved_dashboard();meta=item['capture_metadata']
        self.assertTrue({'OPEN1','OPEN2'}<=symbols)
        self.assertEqual(symbols,{'OPEN1','OTHER','OPEN2'})  # unfiltered while the candidate list is unknown
        self.assertFalse(meta['alert_read_ok']);self.assertIn('Timeout',meta['alert_read_error'])
        self.assertEqual(meta['candidate_filter'],'disabled_alert_read_failed');self.assertNotIn('candidate_rows_only',meta)
    def test_missing_alert_tab_keeps_open_call_rows(self):
        qp.capture_cycle([('chartink_dashboard',self.dashboard())],RULES)
        item,symbols=self.saved_dashboard()
        self.assertTrue({'OPEN1','OPEN2'}<=symbols);self.assertFalse(item['capture_metadata']['alert_read_ok'])
    def test_partial_alert_read_counts_as_failed(self):
        alert=Page('https://chartink.com/alert_triggers/all')
        with mock.patch.object(qp,'day_alert_tables',return_value=([],{'warnings':['Alert page read failed: Timeout']},'')):
            qp.capture_cycle([('chartink_alerts',alert),('chartink_dashboard',self.dashboard())],RULES)
        item,symbols=self.saved_dashboard()
        self.assertEqual(symbols,{'OPEN1','OTHER','OPEN2'});self.assertFalse(item['capture_metadata']['alert_read_ok'])
    def test_successful_alert_read_filters_but_keeps_session_calls(self):
        alert=Page('https://chartink.com/alert_triggers/all')
        with mock.patch.object(qp,'day_alert_tables',return_value=([],{'warnings':[]},'')),mock.patch('captured_streams.alerts',return_value={}):
            qp.capture_cycle([('chartink_alerts',alert),('chartink_dashboard',self.dashboard())],RULES)
        item,symbols=self.saved_dashboard();meta=item['capture_metadata']
        self.assertEqual(symbols,{'OPEN1','OPEN2'})  # OTHER's call is from another session
        self.assertTrue(meta['alert_read_ok']);self.assertIsNone(meta['alert_read_error'])
        self.assertEqual(meta['candidate_filter'],'candidates');self.assertTrue(meta['candidate_rows_only']);self.assertEqual(meta['candidate_count'],2)
    def test_candidate_build_error_disables_filter(self):
        alert=Page('https://chartink.com/alert_triggers/all')
        with mock.patch.object(qp,'day_alert_tables',return_value=([],{'warnings':[]},'')),mock.patch('captured_streams.alerts',side_effect=ValueError('bad row')):
            qp.capture_cycle([('chartink_alerts',alert),('chartink_dashboard',self.dashboard())],RULES)
        item,symbols=self.saved_dashboard()
        self.assertEqual(symbols,{'OPEN1','OTHER','OPEN2'});self.assertIn('candidate build failed',item['capture_metadata']['alert_read_error'])

if __name__=='__main__':unittest.main()
