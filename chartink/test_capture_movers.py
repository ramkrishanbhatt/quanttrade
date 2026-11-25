"""TOP GAINER / TOP LOSER dashboard rows survive the alert_first_v19 candidate filter."""
import unittest
from unittest import mock
import quanttrade_playwright as qp
import test_capture_candidates as base

def table(number,name,rows):return dict(number=number,scanner_name=name,headers=['Sr.','Stock Name','Symbol','LTP'],rows=rows)

class MoverTablesUnfiltered(unittest.TestCase):
    setUp=base.CaptureCycle.setUp  # temp evidence DB with today's OPEN1/OPEN2 calls; save_snapshot captured in self.saved
    def dashboard(self):
        return base.Page('https://chartink.com/dashboard/429885',[base.DASH_TABLE,
            table(1,'TOP GAINER DETECTOR',[['1','Gainer','GAIN1','44'],['2','Open One','OPEN1','101.5']]),
            table(2,'TOP LOSER DETECTOR',[['1','Loser','LOSE1','12']])])
    def capture(self,alert_tables):
        alert=base.Page('https://chartink.com/alert_triggers/all')
        with mock.patch.object(qp,'day_alert_tables',return_value=alert_tables),mock.patch('captured_streams.alerts',return_value={}):
            qp.capture_cycle([('chartink_alerts',alert),('chartink_dashboard',self.dashboard())],base.RULES)
        item,=[i for i in self.saved if i['source']=='chartink_dashboard']
        return item['capture_metadata'],{t['scanner_name']:{r[2] for r in t['rows']} for t in item['tables']}

    def test_filter_on_keeps_every_mover_row(self):
        meta,rows=self.capture(([],{'warnings':[]},''))
        self.assertEqual(meta['candidate_filter'],'candidates')
        self.assertEqual(rows['BREAKOUT DETECTOR'],{'OPEN1','OPEN2'})  # other families stay candidate-only
        self.assertEqual(rows['TOP GAINER DETECTOR'],{'GAIN1','OPEN1'})
        self.assertEqual(rows['TOP LOSER DETECTOR'],{'LOSE1'})
        self.assertEqual(meta['unfiltered_families'],['TOP GAINER DETECTOR','TOP LOSER DETECTOR'])
    def test_failed_alert_read_still_keeps_mover_rows(self):
        meta,rows=self.capture(([],{'warnings':['Alert page read failed: Timeout']},''))
        self.assertEqual(meta['candidate_filter'],'disabled_alert_read_failed')
        self.assertEqual(rows['TOP GAINER DETECTOR'],{'GAIN1','OPEN1'});self.assertEqual(rows['TOP LOSER DETECTOR'],{'LOSE1'})

if __name__=='__main__':unittest.main()
