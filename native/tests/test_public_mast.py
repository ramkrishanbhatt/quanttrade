"""Public-data MAST research: fetch isolation, ticker mapping, exit overlays and same-session shorts. Synthetic only."""
import json,tempfile,unittest
from datetime import date,timedelta
from pathlib import Path
from datetime import datetime
from qtn import mast_core as M
from qtn.backtest import public_data as P, mast_public as X
from qtn.backtest.data import safe_output
ROOT=Path(__file__).resolve().parents[1]
CFG=json.loads(next((ROOT/'rules/staging_mast_weekly').glob('*.json')).read_text())

def wk(i,o,h,l,c):return {'week_start':(date(2020,1,6)+timedelta(weeks=i)).isoformat(),'open':o,'high':h,'low':l,'close':c}

class FakeYF:
 class Ticker:
  def __init__(self,t):self.t=t
  def history(self,**k):
   if self.t=='BAD.NS':raise RuntimeError('x')
   return Frame([(datetime(2026,11,2),{'Open':10.0,'High':12.0,'Low':9.0,'Close':11.0,'Volume':5}),
                 (datetime(2026,11,3),{'Open':11.0,'High':12.0,'Low':10.0,'Close':11.5,'Volume':6})])

class Frame:
 '''Minimal stand-in for the pandas DataFrame yfinance returns (only iterrows is used).'''
 def __init__(self,rows):self.rows=rows
 def iterrows(self):return iter(self.rows)

class Fetch(unittest.TestCase):
 def test_ticker_mapping(self):
  self.assertEqual(P.yahoo_ticker('NIFTY'),'^NSEI');self.assertEqual(P.yahoo_ticker('syngene'),'SYNGENE.NS')
  self.assertEqual(P.yahoo_ticker('^NSEBANK'),'^NSEBANK');self.assertEqual(P.yahoo_ticker('ABC.BO'),'ABC.BO')
 def test_fetch_writes_only_cache_and_reports_errors(self):
  with tempfile.TemporaryDirectory() as d:
   r=P.fetch(['SYNGENE','BAD'],d,yf=FakeYF)
   self.assertEqual(r['SYNGENE']['rows'],2);self.assertIn('error',r['BAD'])
   self.assertEqual([p.name for p in Path(d).iterdir()],['daily_SYNGENE.json.gz'])
   self.assertEqual(P.load(d,'SYNGENE')[1]['close'],11.5);self.assertEqual(P.cached_symbols(d),['SYNGENE'])
 def test_cache_refused_inside_live_data(self):
  with self.assertRaises(ValueError):safe_output(ROOT/'data/yahoo',ROOT)

class Overlays(unittest.TestCase):
 def setUp(self):
  self.bars=[wk(i,100,101,99,100) for i in range(20)]
  self.atr=[10.0]*20
  self.t={'symbol':'S','side':'long','signal_idx':2,'entry_idx':3,'entry_week':self.bars[3]['week_start'],'entry_price':100.0,
          'exit_idx':12,'exit_week':self.bars[12]['week_start'],'exit_price':100.0,'open_at_end':False,'tainted':False}
 def test_breakeven_arms_after_1r_and_is_live_next_week(self):
  self.bars[5]=wk(5,100,116,99,116)          # close >= entry + 1.5*ATR = 115 -> stop to 100 from week 6
  self.bars[6]=wk(6,104,105,98,99)
  x=X.overlay(self.t,self.bars,None,self.atr,CFG,'BREAKEVEN_AFTER_1R')
  self.assertEqual(x['exit_idx'],6);self.assertEqual(x['exit_price'],100.0)
 def test_same_week_close_cannot_trigger_its_own_stop(self):
  self.bars[5]=wk(5,100,116,90,116)
  for i in range(6,20):self.bars[i]=wk(i,110,111,105,110)
  x=X.overlay(self.t,self.bars,None,self.atr,CFG,'BREAKEVEN_AFTER_1R')
  self.assertEqual(x['exit_idx'],12)
 def test_fixed_stop_gap_fills_at_open(self):
  self.bars[7]=wk(7,70,72,65,70)              # stop 80; gap open 70 -> fill 70
  x=X.overlay(self.t,self.bars,None,self.atr,CFG,'STOP_2ATR')
  self.assertEqual((x['exit_idx'],x['exit_price']),(7,70))
 def test_overlay_never_later_than_baseline(self):
  for v in ['BREAKEVEN_AFTER_1R','TRAIL_1R_1P5ATR','TIME_8W','STOP_2ATR']:
   x=X.overlay(self.t,self.bars,None,self.atr,CFG,v);self.assertLessEqual(x['exit_idx'],12,v)
 def test_time_stop_exits_at_open_after_eight_weeks(self):
  x=X.overlay(self.t,self.bars,None,self.atr,CFG,'TIME_8W');self.assertEqual(x['exit_idx'],11)

class V2(Overlays):
 def test_lock_half_of_peak_gain_after_ten_percent(self):
  self.bars[5]=wk(5,100,121,99,120)          # +20% close -> stop 110 from week 6
  self.bars[6]=wk(6,118,119,108,109)
  x=X.overlay(self.t,self.bars,None,self.atr,CFG,'LOCK_50PCT_AFTER_10')
  self.assertEqual((x['exit_idx'],x['exit_price']),(6,110))
 def test_half_at_2r_books_half_at_target(self):
  self.bars[5]=wk(5,101,131,100,105)         # 2R = 3 x ATR10 = 30 -> target 130
  x=X.half_at_2r(self.t,self.bars,self.atr,CFG)
  self.assertAlmostEqual(x['gross_pct'],15.0);self.assertLess(x['net_pct'],15.0)
 def test_daily_st_exit_never_later_than_weekly_baseline(self):
  daily=[{'date':(date(2020,1,6)+timedelta(days=i)).isoformat(),'open':100,'high':101,'low':99,'close':100} for i in range(140)]
  x=X.daily_st_exit(self.t,daily,CFG)
  self.assertLessEqual(x['exit_week'],self.t['exit_week'])

class Shorts(unittest.TestCase):
 def test_short_is_first_session_open_to_close(self):
  daily=[{'date':'2026-11-02','open':100.0,'high':101,'low':95,'close':96.0},{'date':'2026-11-03','open':96.0,'high':97,'low':90,'close':91.0}]
  s=X.short_session({'symbol':'S','signal_week':'2026-10-26','entry_week':'2026-11-02'},daily,CFG)
  self.assertEqual((s['entry_date'],s['entry_price'],s['exit_price']),('2026-11-02',100.0,96.0))
  self.assertAlmostEqual(s['gross_pct'],4.0);self.assertLess(s['net_pct'],4.0)
 def test_no_session_in_entry_week_is_skipped(self):
  self.assertIsNone(X.short_session({'symbol':'S','signal_week':'a','entry_week':'2026-11-02'},[{'date':'2026-11-10','open':1,'high':1,'low':1,'close':1}],CFG))

class StOnly(unittest.TestCase):
 def test_holds_through_neutral_until_close_below_supertrend(self):
  bars=[wk(i,100,101,99,100) for i in range(8)]
  states=[{'st':90,'close':100,'reason':None}]*8;states=[dict(s) for s in states]
  states[5]['close']=95;states[6]['close']=85      # 95 > st (NEUTRAL hold); 85 < st -> exit at week 7 open
  t={'entry_idx':3,'entry_price':100.0,'open_at_end':False,'tainted':False,'exit_idx':4}
  x=X.st_only(t,bars,states,CFG);self.assertEqual(x['exit_idx'],7)


class Corrections(unittest.TestCase):
 """2026-11-04 corrections after Astra's review."""
 def test_observable_drops_future_and_forming_sessions(self):
  d=[{'date':x} for x in ('2026-11-02','2026-11-03','2026-11-05')]
  self.assertEqual([r['date'] for r in X.observable(d,'2026-11-03T10:00:00+05:30')],['2026-11-02'])
  self.assertEqual([r['date'] for r in X.observable(d,'2026-11-03T15:30:00+05:30')],['2026-11-02','2026-11-03'])
  self.assertEqual([r['date'] for r in X.observable(d,'2026-11-03T10:30:00+00:00')],['2026-11-02','2026-11-03'],'16:00 IST')
 def test_run_never_passes_future_daily_rows(self):
  from unittest.mock import patch
  seen=[];daily=[{'date':'2026-11-02','open':1,'high':1,'low':1,'close':1,'volume':1},{'date':'2026-11-05','open':1,'high':1,'low':1,'close':1,'volume':1}]
  with tempfile.TemporaryDirectory() as d,patch.object(X.P,'load',return_value=daily),patch.object(X,'symbol_trades',side_effect=lambda s,ds,*a:seen.extend(ds) or []):
   X.run(d,d,next((ROOT/'rules/staging_mast_weekly').glob('*.json')),['S'],as_of='2026-11-03T10:00:00+05:30')
  self.assertEqual({r['date'] for r in seen},{'2026-11-02'})
 def test_earlier70_censors_outcomes_after_split(self):
  t=lambda ew,xw,net:{'entry_week':ew,'exit_week':xw,'net_pct':net,'open_at_end':False,'tainted':False,'gross_pct':net}
  b=X.block([t('2021-01-04','2021-02-01',5.0),t('2021-09-27','2022-03-07',40.0)],'2021-10-11')
  self.assertEqual((b['closed'],b['open'],b['mean_net_pct']),(1,1,5.0))
  self.assertIsNone(b['open_mean_gross_pct'],'a censored trade must not reveal its later return')
  f=X.block([t('2021-09-27','2022-03-07',999.0)],'2021-10-11');self.assertIsNone(f['open_mean_gross_pct'])
 def test_leg_costs_sum_to_live_round_trip(self):
  cc=CFG['costs'];q,ep,xp=100,200.0,230.0
  self.assertAlmostEqual(X.leg_cost('buy',q*ep,cc)+X.leg_cost('sell',q*xp,cc),M.delivery_costs('long',q,ep,xp,cc)['total'],places=1)
 def test_half_at_2r_pays_one_entry_order(self):
  bars=[wk(i,100,100,100,100) for i in range(4)];bars[2]=wk(2,100,140,100,120)
  atr=[10.0]*4;cc=CFG['costs'];Q=CFG['execution']['backtest_notional_inr']/100
  t={'signal_idx':0,'entry_idx':1,'entry_price':100.0,'exit_idx':3,'exit_price':110.0,'open_at_end':False,'gross_pct':10.0}
  x=X.half_at_2r(t,bars,atr,CFG)
  cost=X.leg_cost('buy',Q*100,cc)+X.leg_cost('sell',Q/2*130,cc)+X.leg_cost('sell',Q/2*110,cc)
  self.assertAlmostEqual(x['gross_pct'],20.0);self.assertAlmostEqual(x['net_pct'],20.0-100*cost/(Q*100))
  two_round_trips=M.delivery_costs('long',Q/2,100,130,cc)['total']+M.delivery_costs('long',Q/2,100,110,cc)['total']
  self.assertLess(cost,two_round_trips,'old model double-charged the entry order')
  self.assertEqual((x['partial_exit_week'],x['partial_exit_price']),(bars[2]['week_start'],130.0))
  o=X.half_at_2r({**t,'open_at_end':True,'gross_pct':15.0},bars,atr,CFG)
  self.assertIsNone(o['net_pct']);self.assertEqual(o['open_half_gross_pct'],15.0)
  self.assertAlmostEqual(o['realised_half_net_inr'],round(Q/2*30-X.leg_cost('buy',Q*100,cc)-X.leg_cost('sell',Q/2*130,cc),2))
 def test_trade_rows_keep_partial_exit_fields(self):
  import csv,gzip,io
  with tempfile.TemporaryDirectory() as d:
   X.write_rows(Path(d),[{'variant':'HALF_AT_2R','partial_exit_week':'2021-01-04','partial_exit_price':130.0,'realised_half_net_inr':1234.5,'open_half_gross_pct':15.0}])
   r=list(csv.DictReader(io.StringIO(gzip.decompress((Path(d)/'trade_rows.csv.gz').read_bytes()).decode())))[0]
  self.assertEqual((r['partial_exit_week'],r['realised_half_net_inr'],r['open_half_gross_pct']),('2021-01-04','1234.5','15.0'))
 def test_clustered_diff_resamples_weeks(self):
  a=[{'entry_week':'w%d'%i,'net_pct':1.0+i%2,'open_at_end':False,'tainted':False} for i in range(20)]
  b=[{'entry_week':'w%d'%i,'net_pct':0.0,'open_at_end':False,'tainted':False} for i in range(20)]
  r=X.clustered_diff(a,b,B=200)
  self.assertAlmostEqual(r['diff_mean_net_pct'],1.5);self.assertEqual(r['weeks'],20)
  self.assertTrue(r['ci_bonferroni_12'][0]<=r['ci95'][0]<=1.5<=r['ci95'][1]<=r['ci_bonferroni_12'][1])

 def test_st_only_admits_one_position_per_symbol(self):
  from unittest.mock import patch
  bars=[wk(i,100,101,99,100) for i in range(600)]
  states=[{'week_start':b['week_start'],'st':90,'close':100,'reason':None,'flags':[],'state':'BULL'} for b in bars]
  states[205]['close']=85                     # first ST-only hold exits at week 206 open
  tr=lambda e,x:{'side':'long','entry_week':bars[e]['week_start'],'signal_week':bars[e-1]['week_start'],'signal_idx':e-1,'entry_idx':e,
                 'entry_price':100.0,'exit_idx':x,'exit_week':bars[x]['week_start'],'exit_price':100.0,'open_at_end':False,'tainted':False,
                 'gross_pct':0.0,'net_pct':-0.2,'hold_weeks':x-e}
  trades=[tr(200,202),tr(204,206),tr(210,212)]   # the second baseline entry overlaps the first ST-only hold
  with patch.object(X,'weekly',return_value=bars),patch.object(M,'weekly_states',return_value=states),\
       patch.object(M,'replay_symbol',return_value=trades),patch.object(M,'fresh_signal',return_value=None):
   rows=X.symbol_trades('S',[],CFG,'2026-11-04',{})
  st=[r['entry_week'] for r in rows if r['variant']=='EXIT_ST_ONLY'];base=[r for r in rows if r['variant']=='BASELINE']
  self.assertEqual(st,[bars[200]['week_start'],bars[210]['week_start']]);self.assertEqual(len(base),3)
  self.assertTrue(all(r['mfe_pct'] is None for r in rows if r['variant']=='EXIT_ST_ONLY'))

if __name__=='__main__':unittest.main()
