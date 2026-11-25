"""Independent accounting, causality and isolation regression tests; synthetic inputs only."""
import copy,json,sqlite3,tempfile,unittest
from datetime import date,timedelta
from pathlib import Path
from unittest.mock import patch
from qtn.backtest import swing_reference as W
from qtn.backtest.swing_research import CorrectedSwing
from qtn.backtest.data import read_only,time_split,month_chunks,safe_output,parity,capabilities
from qtn.backtest.ranking import stats,cluster_interval,wilson
from qtn.backtest.download import download
from qtn.backtest.event_replay import replay
ROOT=Path(__file__).resolve().parents[1]
CFG=json.loads((ROOT/'qtn/backtest/swing_source_config.json').read_text())

def series(gap=False):
    rows=[]
    for i in range(35):
        c=60 if gap and i>=32 else 100
        rows.append([(date(2025,1,1)+timedelta(days=i)).isoformat()+'T00:00:00+05:30',c,c+1,c-1,c,1000000,0])
    return W.series_from_upstox('K','S',rows,CFG)

def run(cls,gap=False):
    s=series(gap);cfg=copy.deepcopy(CFG);cfg['risk']['starting_equity_inr']=100000
    cfg['exits']['time_stop_bars']=2
    sig={'key':'K','symbol':'S','setup':'BREAKOUT','label':'RANGE BREAKOUT','date':s.dates[30],
        'rs_pct':90,'adv_shares':1000000,'signal_close':100,'structure_low':96,'atr':2}
    with patch.object(cls,'scan',lambda self,d:[sig] if d==s.dates[30] else []):
        return cls({'K':s},cfg).run(s.dates[30],s.dates[-1])

class Accounting(unittest.TestCase):
    def test_fees_debited_and_cash_reconciles(self):
        r=run(CorrectedSwing)
        self.assertEqual(len(r['trades']),1)
        self.assertAlmostEqual(r['equity_curve'][-1][1],r['starting_equity']+sum(t['net_inr'] for t in r['trades']),places=2)
        self.assertAlmostEqual(r['accounting_residual'],0,places=2)
        old=run(W.Backtest)
        self.assertGreater(old['equity_curve'][-1][1],r['equity_curve'][-1][1])
    def test_ca_keeps_liability_no_invented_sale(self):
        r=run(CorrectedSwing,True)
        self.assertEqual(r['status'],'PROVISIONAL');self.assertEqual(r['quarantined'],['K'])
        self.assertEqual(r['trades'],[]);self.assertTrue(r['open_at_end'][0]['quarantined'])
        self.assertAlmostEqual(r['accounting_residual'],0,places=2)
        self.assertGreater(r['equity_curve'][-1][1],99000)
        old=run(W.Backtest,True)
        self.assertLess(old['equity_curve'][-1][1],90000)
    def test_no_negative_cash_after_entry_fees(self):
        r=run(CorrectedSwing);self.assertGreaterEqual(r['cash_final'],0)

class Isolation(unittest.TestCase):
    def test_readonly_rejects_mutations(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d,'x.db');c=sqlite3.connect(p);c.execute('create table x(v)');c.commit();c.close()
            b=p.read_bytes();r=read_only(p)
            with self.assertRaises(sqlite3.OperationalError):r.execute('insert into x values(1)')
            r.close();self.assertEqual(b,p.read_bytes())
    def test_protected_output_refused(self):
        with self.assertRaises(ValueError):safe_output(ROOT/'data/test_research',ROOT)
    def test_time_split_and_month_limits(self):
        a,b=time_split(['2026-01-%02d'%i for i in range(1,11)])
        self.assertEqual(len(b),3);self.assertLess(max(a),min(b))
        self.assertEqual(list(month_chunks('2024-02-28','2024-03-02')),[('2024-02-28','2024-02-29'),('2024-03-01','2024-03-02')])
    def test_download_dependency_injected_and_isolated(self):
        class Fake:
            def historical_candles(self,*args):return [['2026-01-05T09:15:00+05:30',100,101,99,100,5]]
        with tempfile.TemporaryDirectory() as d:
            r=download(Fake(),'K','2026-01-01','2026-01-31',Path(d,'out'),ROOT)
            self.assertEqual(len(r['candles']),1)
    def test_capability_blocks_silent_flow_substitution(self):
        r=capabilities({'exit_policy':{'fast_reversal':{'enabled':True}}})
        self.assertFalse(r['as_written_exact_replay']);self.assertFalse(r['ohlcv_proxy_allowed'])

class Evidence(unittest.TestCase):
    def test_entry_parity_detects_mismatch(self):
        a=[dict(symbol='A',side='long',entry_time='t',entry_price=100)]
        self.assertTrue(parity(a,a)['exact_match'])
        self.assertFalse(parity(a,[dict(a[0],entry_price=101)])['exact_match'])
        self.assertFalse(parity(a,a+a)['exact_match'])
    def test_cluster_reproducible_and_zero_crosses(self):
        self.assertEqual(cluster_interval([(1,100),(-1,100)]),cluster_interval([(1,100),(-1,100)]))
        lo,hi=cluster_interval([(1,100),(-1,100)]);self.assertLess(lo,0);self.assertGreater(hi,0)
    def test_weighted_and_unweighted_are_not_confused(self):
        ps=[dict(closed=True,notional=10000,gross_pct=1,gross_pnl=100,cost=0,net_pct=1,session='d'),dict(closed=True,notional=100,gross_pct=-2,gross_pnl=-2,cost=0,net_pct=-2,session='d')]
        s=stats(ps);self.assertGreater(s['booked_contribution_net_pct'],0);self.assertLess(s['expectancy_net_trade_pct'],0)
    def test_wilson_bounds(self):
        lo,hi=wilson(44,100);self.assertLess(lo,44);self.assertGreater(hi,44)
    def test_reference_indicator_does_not_see_future(self):
        s=series();rows=[[d+'T00:00:00+05:30',o,h,l,c,v,0] for d,o,h,l,c,v in zip(s.dates,s.o,s.h,s.l,s.c,s.v)]
        rows.append(['2025-02-05T00:00:00+05:30',50,51,49,50,9000000,0])
        after=W.series_from_upstox('K','S',rows,CFG)
        self.assertEqual(s.ema_f[-1],after.ema_f[len(s.c)-1])
        self.assertEqual(s.atr[-1],after.atr[len(s.c)-1])
    def test_production_entry_fixture_is_repeatable_not_live_parity(self):
        rules=json.loads((ROOT/'rules/native_v1_main.json').read_text())
        keep={'BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','VOLUME BLAST DETECTOR'}
        rules['families']=[f for f in rules['families'] if f['name'] in keep]
        for f in rules['families']:f['condition']={'left':'ltp','op':'>','right':0}
        snap=dict(ltp=105,d_vwap=103,m15_session_vwap=104,m5_close=104,m5_open=103,m1_open=104.5,
          day_range_location=.8,d_close=105,d_ema20=99,m15_close=104,m15_ema20=102,
          m15_high=104,m15_low=103,m15_atr14=.5,m5_high=104.2,m5_low=103,m5_atr14=.4)
        q={'ltp':105,'recv':'2026-11-03T10:00:03+05:30','ltt':'2026-11-03T10:00:03+05:30'}
        events=[{'kind':'boundary','time':'2026-11-03T10:00:04+05:30','boundary':'2026-11-03T10:00:00+05:30',
         'members':[{'symbol':'S','instrument_key':'K','snapshot':snap,'quote':q,'kinds':['m1','m5'], 'fresh':{'m1':True,'m5':True}}]}]
        first=replay(rules,'2026-11-03',events)
        self.assertEqual(len(first['positions']),1)
        second=replay(rules,'2026-11-03',events,first['positions'])
        self.assertTrue(second['parity']['exact_match'])
    def test_production_adapter_rejects_future_bar(self):
        rules=json.loads((ROOT/'rules/native_v1_main.json').read_text())
        events=[{'kind':'completed_bar','time':'2026-11-03T09:15:30+05:30','symbol':'S','bar':{'start':'2026-11-03T09:15:00+05:30','open':100,'high':101,'low':99,'close':100,'volume':10}}]
        with self.assertRaisesRegex(ValueError,'Forming'):replay(rules,'2026-11-03',events)
    def test_production_adapter_rejects_reversed_clock(self):
        rules=json.loads((ROOT/'rules/native_v1_main.json').read_text())
        events=[{'kind':'quote','time':f'2026-11-03T09:{m}:00+05:30','symbol':'S','quote':{'recv':f'2026-11-03T09:{m}:00+05:30','ltt':f'2026-11-03T09:{m}:00+05:30','ltp':100}} for m in ['17','16']]
        with self.assertRaisesRegex(ValueError,'chronological'):replay(rules,'2026-11-03',events)

class WeeklyCausality(unittest.TestCase):
    def test_weekly_trail_applies_only_next_week(self):
        from qtn.backtest.mast_research import challenger
        cfg=json.loads(next((ROOT/'rules/staging_mast_weekly').glob('*.json')).read_text())
        bars=[dict(week_start=(date(2025,1,6)+timedelta(weeks=i)).isoformat(),open=100,high=101,low=99,close=100) for i in range(15)]
        bars[10].update(open=100,high=111,low=99,close=110)
        bars[11].update(open=110,high=111,low=100,close=101)
        t=dict(entry_idx=10,signal_idx=9,entry_price=100,exit_idx=14,exit_price=100,exit_week=bars[14]['week_start'],open_at_end=False)
        r=challenger(t,bars,cfg,'TRAIL_1R_1P5ATR')
        self.assertEqual(r['exit_idx'],11) # first bar's old low cannot hit its newly-created trail
        b=copy.deepcopy(bars);b[13]['close']=300
        self.assertEqual(r['exit_price'],challenger(t,b,cfg,'TRAIL_1R_1P5ATR')['exit_price'])

if __name__=='__main__':unittest.main()
