import json,sqlite3,unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import early_gainer_shadow as eg
CFG=json.loads((Path(__file__).resolve().parent/'rules_research_early_gainer_v0.json').read_text())
DAY='2026-10-19'

def utc(hm,day=DAY):return datetime.fromisoformat(f'{day}T{hm}:00').replace(tzinfo=ZoneInfo('Asia/Kolkata')).astimezone(ZoneInfo('UTC')).isoformat()
def row(ltp,o=100,h=None,l=95,chg=3,vol=50000,atr=4):
    return {'ltp':str(ltp),'daily open':str(o),'daily high':str(h if h is not None else max(ltp,o)),'daily low':str(l),'% change':str(chg),'daily volume':str(vol),'avg true range':str(atr)}

def db(alerts,alert_rows,quotes):
    """alerts: (symbol,family,'HH:MM'); alert_rows: (family,'HH:MM',declared,listed); quotes: ('HH:MM',symbol,row)."""
    c=sqlite3.connect(':memory:')
    c.execute('CREATE TABLE captured_alert_baseline(session,symbol,family,triggered,first_captured,declared_count,enumerated_count)')
    c.execute('CREATE TABLE captured_alert_rows(session,family,triggered,first_captured,declared_count,enumerated_count,symbols_json)')
    c.execute('CREATE TABLE dashboard_row_history(id INTEGER PRIMARY KEY,captured_at_utc,symbol,scanner_family,columns_json)')
    c.executemany('INSERT INTO captured_alert_baseline VALUES(?,?,?,?,?,1,1)',[(DAY,s,f,utc(t),utc(t)) for s,f,t in alerts])
    c.executemany('INSERT INTO captured_alert_rows VALUES(?,?,?,?,?,?,"[]")',[(DAY,f,utc(t),utc(t),d,n) for f,t,d,n in alert_rows])
    c.executemany('INSERT INTO dashboard_row_history(captured_at_utc,symbol,scanner_family,columns_json) VALUES(?,?,"TOP GAINER DETECTOR",?)',
                  [(utc(t),s,json.dumps({k.title():v for k,v in r.items()})) for t,s,r in quotes])
    return c

G,L='TOP GAINER DETECTOR','TOP LOSER DETECTOR'

class Exclusions(unittest.TestCase):
    def test_rules(self):
        self.assertIsNone(eg.exclusion(row(110),'long',CFG))
        self.assertEqual(eg.exclusion(row(19.5,o=19,l=18.5),'long',CFG),'PRICE_BELOW_MINIMUM')
        self.assertEqual(eg.exclusion(row(120,o=120,h=120,l=120,chg=12),'long',CFG),'CIRCUIT_LOCKED')  # open==high==low
        for chg in (19.98,10,5.1):self.assertEqual(eg.exclusion(row(120,h=120,chg=chg),'long',CFG),'CIRCUIT_LOCKED',chg)
        self.assertIsNone(eg.exclusion(row(119,h=120,chg=19.98),'long',CFG))  # off the high: not locked
        self.assertIsNone(eg.exclusion(row(120,h=120,chg=7),'long',CFG))      # at the high, not a band
        self.assertEqual(eg.exclusion(row(110,vol=0),'long',CFG),'NO_DAILY_VOLUME')
        self.assertEqual(eg.exclusion({**row(110),'daily volume':'NaN'},'long',CFG),'NO_DAILY_VOLUME')
    def test_short_mirror(self):
        self.assertEqual(eg.exclusion(row(80,o=100,h=100,l=80,chg=-20),'short',CFG),'CIRCUIT_LOCKED')
        self.assertIsNone(eg.exclusion(row(80,o=100,h=100,l=80,chg=-7),'short',CFG))

class Simulation(unittest.TestCase):
    def path(self,*pts):return [(utc(t),row(q)) for t,q in pts]
    def test_atr_stop_books_observed_ltp(self):
        r=eg.simulate('long',utc('09:30'),row(100),self.path(('09:35',99),('09:40',95.5)),CFG)
        self.assertEqual((r['exit_reason'],r['exit_price'],r['initial_stop']),('ATR_STOP',95.5,96))
    def test_trailing_stop_tightens_only(self):
        r=eg.simulate('long',utc('09:30'),row(100),self.path(('09:35',106),('09:40',104),('09:45',101.9)),CFG)
        self.assertEqual((r['exit_reason'],r['trailing_stop'],r['exit_price']),('TRAIL_STOP',102,101.9))
    def test_time_exit_and_no_lookahead(self):
        # the 09:30 quote is the entry snapshot itself; it can never stop the trade
        r=eg.simulate('long',utc('09:30'),row(100),[(utc('09:30'),row(50))]+self.path(('12:00',103),('15:21',104)),CFG)
        self.assertEqual((r['exit_reason'],r['exit_price'],r['closed']),('TIME_1520',104,True))
    def test_unresolved_without_1520_quote(self):
        r=eg.simulate('long',utc('09:30'),row(100),self.path(('15:01',103)),CFG)
        self.assertFalse(r['closed']);self.assertEqual((r['exit_reason'],r['exit_price']),('UNRESOLVED_NO_1520_QUOTE',103))
    def test_short_mirrored(self):
        r=eg.simulate('short',utc('09:30'),row(100),self.path(('09:35',94),('09:40',98.1)),CFG)
        self.assertEqual((r['exit_reason'],r['trailing_stop'],r['exit_price']),('TRAIL_STOP',98,98.1))

class Session(unittest.TestCase):
    def run_db(self,loser_rows=((L,'09:25',150,150),)):
        c=db(alerts=[('WIN',G,'09:16'),('WIN',G,'09:25'),('WIN',G,'09:40'),('LATE',G,'10:45'),('DARK',G,'09:30'),('PENNY',G,'09:30'),('SLOW',G,'09:30'),('DOWN',L,'09:25')],
             alert_rows=[(G,'09:25',250,199),*loser_rows],
             quotes=[('09:25','WIN',row(90)),('09:26','WIN',row(100)),('09:40','WIN',row(108)),('15:21','WIN',row(107)),
                     ('09:31','PENNY',row(15,o=14,l=13)),('15:22','PENNY',row(16,o=14,l=13)),('09:50','SLOW',row(50)),
                     ('09:26','DOWN',row(100)),('15:22','DOWN',row(97))])
        return eg.run_session(c,DAY,CFG)
    def test_denominator_and_entry(self):
        long=self.run_db()['sides']['long'];recs={r['symbol']:r for r in long['records']}
        self.assertEqual(set(recs),{'WIN','DARK','PENNY','SLOW'})  # LATE triggered only after 10:30
        self.assertEqual(long['alerted_symbols_in_window'],4)
        w=recs['WIN']
        self.assertEqual((w['trigger_ist'],w['day_first_trigger_ist'],w['entry_ist'],w['entry_price']),('09:25','09:16','09:26',100))  # strictly after trigger
        self.assertEqual((w['status'],w['exit_reason'],w['return_pct']),('CALL','TIME_1520',7.0))
        self.assertEqual((recs['DARK']['status'],recs['SLOW']['status']),('NO_QUOTE','NO_QUOTE'))  # SLOW: 20 min > 15 min delay cap
        self.assertEqual((recs['PENNY']['status'],recs['PENNY']['reason'],recs['PENNY']['return_pct']),('EXCLUDED','PRICE_BELOW_MINIMUM',6.667))
        self.assertEqual(long['calls']['closed_win_pct'],100.0);self.assertEqual(long['excluded']['mean_closed_return_pct'],6.667)
        self.assertEqual(long['alert_truncation']['entry_window']['truncated_rows'],1)
    def test_short_runs_only_when_alert_rows_complete(self):
        short=self.run_db()['sides']['short']
        self.assertTrue(short['enabled']);self.assertEqual(short['records'][0]['return_pct'],3.0)
        short=self.run_db(loser_rows=((L,'09:25',2000,199),))['sides']['short']
        self.assertFalse(short['enabled']);self.assertIn('SCANNER FILTER PROBLEM',short['disabled_reason']);self.assertEqual(short['calls']['n'],0)
    def test_promotion_gate(self):
        res=self.run_db()
        self.assertTrue(eg.cumulative([res]*9,CFG)['promotion'].startswith('NOT ELIGIBLE'))
        self.assertTrue(eg.cumulative([res]*10,CFG)['promotion'].startswith('REVIEWABLE'))

if __name__=='__main__':unittest.main()
