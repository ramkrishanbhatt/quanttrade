"""Card chart candles: read-only, IST bucketing from 09:15, today's minutes extend the daily bar; forming cached periods
are reconciled, official ones kept; parsed-file cache bounded; intraday reads limited to a recent window."""
import gzip,json,os,sqlite3,tempfile,unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from qtn import chart_data as C

def db(path,rows):
    c=sqlite3.connect(path);c.execute('CREATE TABLE candles_1m(instrument_key TEXT,start_ist TEXT,o REAL,h REAL,l REAL,c REAL,v INT,source TEXT)')
    c.executemany('INSERT INTO candles_1m VALUES(?,?,?,?,?,?,?,?)',rows);c.commit();c.close()

class Candles(unittest.TestCase):
    def setUp(self):
        self.d=tempfile.TemporaryDirectory();self.root=Path(self.d.name)
        (self.root/'cache').mkdir()
        rows=[('K','2026-11-03T%02d:%02d:00+05:30'%divmod(9*60+15+i,60),100+i,101+i,99+i,100.5+i,10,'t') for i in range(40)]
        db(self.root/'q.sqlite3',rows)
        with gzip.open(self.root/'cache/daily_2026-11-02.json.gz','wt') as f:
            json.dump({'K':[['2026-10-31T00:00:00+05:30',90,95,89,94,1000,0],['2026-10-30T00:00:00+05:30',88,91,87,90,900,0]]},f)
        class Cfg:data_dir=self.root;db_path=self.root/'q.sqlite3'
        self.cfg=Cfg;self.m={'ABC':{'instrument_key':'K'}}
    def tearDown(self):self.d.cleanup()
    def test_15m_buckets_start_at_0915_ist(self):
        b=C.candles(self.cfg,self.m,'abc','15m')['bars']
        self.assertEqual(len(b),3);self.assertEqual(b[0]['t']%86400,9*3600+15*60)
        self.assertEqual((b[0]['o'],b[0]['h'],b[0]['c'],b[0]['v']),(100,115,114.5,150))
    def test_daily_cache_extended_by_todays_minutes(self):
        b=C.candles(self.cfg,self.m,'ABC','1d')['bars']
        self.assertEqual([x['o'] for x in b],[88,90,100]);self.assertEqual(b[-1]['c'],139.5)
    def test_weekly_from_daily_when_no_weekly_cache(self):
        b=C.candles(self.cfg,self.m,'ABC','1w')['bars']
        self.assertEqual(len(b),2);self.assertEqual(b[-1]['o'],100)   # 30-31 Oct week, then the 2 Nov week
    def test_unknown_symbol_and_bad_tf(self):
        self.assertEqual(C.candles(self.cfg,self.m,'ZZZ','15m')['bars'],[])
        with self.assertRaises(ValueError):C.candles(self.cfg,self.m,'ABC','2m')
    def test_database_opened_read_only(self):
        with self.assertRaises(sqlite3.OperationalError):
            c=sqlite3.connect((self.root/'q.sqlite3').resolve().as_uri()+'?mode=ro',uri=True);c.execute('DELETE FROM candles_1m')
        self.assertEqual(len(C.minutes(self.cfg.db_path,'K')),40)

    def _stamp(self,path,ist):
        t=datetime.fromisoformat(ist).astimezone(timezone.utc).timestamp();os.utime(path,(t,t))
    def _forming_daily(self,written):
        p=self.root/'cache/daily_2026-11-03.json.gz'
        with gzip.open(p,'wt') as f:json.dump({'K':[['2026-11-03T00:00:00+05:30',100,150,95,101,5,0],['2026-10-31T00:00:00+05:30',90,95,89,94,1000,0]]},f)
        self._stamp(p,written);C._memo.clear()
        return C.candles(self.cfg,self.m,'ABC','1d')['bars']
    def test_forming_same_day_cache_bar_reconciled_with_newer_minutes(self):
        b=self._forming_daily('2026-11-03T09:30:00+05:30')   # written mid-session: the 3 Nov row was forming
        self.assertEqual(len(b),2);self.assertEqual((b[-1]['o'],b[-1]['h'],b[-1]['l'],b[-1]['c'],b[-1]['v']),(100,150,95,139.5,400))
    def test_official_same_day_cache_bar_never_overwritten_by_minutes(self):
        b=self._forming_daily('2026-11-03T22:35:00+05:30')   # written after the close: official bar
        self.assertEqual((b[-1]['h'],b[-1]['c'],b[-1]['v']),(150,101,5))
    def _weekly(self,as_of):
        (self.root/'mast_weekly').mkdir(exist_ok=True)
        with gzip.open(self.root/'mast_weekly/weekly_bars_latest.json.gz','wt') as f:
            json.dump({'as_of':as_of,'bars':{'ABC':[{'week_start':'2026-10-26','open':80,'high':96,'low':79,'close':94,'volume':5000},
                                                    {'week_start':'2026-11-02','open':99,'high':160,'low':98,'close':120,'volume':7}]}},f)
        C._memo.clear();return C.candles(self.cfg,self.m,'ABC','1w')['bars']
    def test_forming_cached_week_reconciled(self):
        b=self._weekly('2026-11-03T08:00:00+05:30')
        self.assertEqual(len(b),2);self.assertEqual((b[-1]['o'],b[-1]['h'],b[-1]['l'],b[-1]['c'],b[-1]['v']),(99,160,98,139.5,400))
        self.assertEqual(b[0]['c'],94,'completed earlier week untouched')
    def test_completed_cached_week_kept(self):
        b=self._weekly('2026-11-07T08:00:00+05:30')
        self.assertEqual((b[-1]['c'],b[-1]['v']),(120,7))
    def test_parsed_file_cache_bounded(self):
        C._memo.clear()
        for i in range(5):
            p=self.root/('cache/daily_2026-12-%02d.json.gz'%(i+1))
            with gzip.open(p,'wt') as f:json.dump({'K':[]},f)
            C._cached(p)
        self.assertLessEqual(len(C._memo),C.MEMO_MAX);C._memo.clear()
    def test_intraday_read_window(self):
        old=[('K','2026-06-01T09:15:00+05:30',1,1,1,1,1,'t')]
        c=sqlite3.connect(self.root/'q.sqlite3');c.executemany('INSERT INTO candles_1m VALUES(?,?,?,?,?,?,?,?)',old);c.commit();c.close()
        self.assertEqual(len(C.minutes(self.cfg.db_path,'K',days=10)),40,'old minutes outside the window are not read')
        self.assertEqual(len(C.minutes(self.cfg.db_path,'K')),41)

if __name__=='__main__':unittest.main()
