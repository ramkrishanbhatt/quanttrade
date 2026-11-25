"""MAST weekly on public daily history: paired long-exit variants, same-session shorts, NIFTY regime tags.

Uses qtn.mast_core unchanged (live state, signal and replay code). Pre-registered variants are in
experiments_public_mast.json. Research only: nothing here is loaded by the desk.

2026-11-04 corrections (Astra review): daily rows are cut to sessions completed by as_of before any use; the earlier70
view censors outcomes at the holdout start; HALF_AT_2R pays one entry order and two sell legs; overlays no longer carry
the baseline's MFE/giveback; EXIT_ST_ONLY is a stateful one-position-per-symbol replay with full-window taint and is
excluded from promotion; shorts are labelled DAILY_CLOSE_PROXY; week-clustered filter differences are reported with a
multiplicity-adjusted interval; trade rows and an input manifest are written for reproducibility."""
import csv,gzip,hashlib,io,json,random,statistics
from datetime import datetime,timedelta,timezone
from pathlib import Path
from qtn import mast_core as M
from . import public_data as P
from .data import time_split

LONG=['BASELINE','EXIT_ST_ONLY','BREAKEVEN_AFTER_1R','TRAIL_1R_1P5ATR','TIME_8W','STOP_2ATR','NIFTY_BULL_FILTER',
      'DAILY_ST_EXIT','HALF_AT_2R','LOCK_50PCT_AFTER_10']   # last three: V2, registered post-hoc
SHORT=['SHORT_SAME_SESSION','SHORT_NIFTY_BEAR_FILTER']
START='2010-01-04'
NOT_PROMOTABLE={'EXIT_ST_ONLY':'per-trade research view only; survivor-biased long holds; not a portfolio result'}
SHORT_EXIT_MODEL='DAILY_CLOSE_PROXY'   # not the live first-quote-at/after-15:20 square-off
IST=timezone(timedelta(hours=5,minutes=30))

def observable(daily,as_of):
 """Daily rows whose session had closed (15:30 IST) by as_of. Future or still-forming sessions are dropped."""
 a=datetime.fromisoformat(as_of)
 a=(a if a.tzinfo else a.replace(tzinfo=timezone.utc)).astimezone(IST)
 last=a.date().isoformat() if (a.hour,a.minute)>=(15,30) else (a.date()-timedelta(days=1)).isoformat()
 return [r for r in daily if r['date'][:10]<=last]

def weekly(daily,as_of):
 return M.completed_weeks(M.resample_daily_to_weeks(daily),as_of)

def _close(t,bars,cfg,idx,price):
 t=dict(t);t.update(exit_idx=idx,exit_week=bars[idx]['week_start'],exit_price=price,open_at_end=False,exit_pending=False)
 qty=cfg['execution']['backtest_notional_inr']/t['entry_price']
 cost=M.delivery_costs('long',qty,t['entry_price'],price,cfg['costs'])['total']
 g=100*(price/t['entry_price']-1);t.update(gross_pct=g,net_pct=g-100*cost/(qty*t['entry_price']),hold_weeks=idx-t['entry_idx'])
 return t

def _mark(t,bars):
 t=dict(t);last=len(bars)-1;px=bars[last]['close']
 t.update(open_at_end=True,mark_price=px,gross_pct=100*(px/t['entry_price']-1),net_pct=None)
 return t

def overlay(t,bars,states,atr,cfg,mode):
 """Stop/time overlays: the earlier of the overlay or the baseline exit. A stop set from week i's close is live
 from week i+1; the entry week's stop (STOP_2ATR) is live from the entry open onward."""
 e=t['entry_idx'];base=t.get('exit_idx') if not t.get('open_at_end') else None
 a=atr[t['signal_idx']];R=1.5*a if a else None;ep=t['entry_price']
 stop=ep-2*a if (mode=='STOP_2ATR' and a) else None;peak=ep
 for i in range(e,len(bars)):
  b=bars[i]
  if base is not None and i>=base:return dict(t)
  if mode=='TIME_8W' and i-e>=8:return _close(t,bars,cfg,i,b['open'])
  if stop is not None and b['low']<=stop:return _close(t,bars,cfg,i,min(b['open'],stop) if i>e else stop)
  peak=max(peak,b['close'])
  if R and b['close']>=ep+R:
   if mode=='BREAKEVEN_AFTER_1R':stop=max(stop or ep,ep)
   if mode=='TRAIL_1R_1P5ATR' and atr[i]:
    c=peak-1.5*atr[i]
    if c<b['close']:stop=max(stop or float('-inf'),c)
  if mode=='LOCK_50PCT_AFTER_10' and peak>=ep*1.10:stop=max(stop or ep,ep+0.5*(peak-ep))
 return dict(t) if base is not None else _mark(t,bars)

def leg_cost(side,value,cc):
 """One order's share of mast_core.delivery_costs (same schedule): side 'buy' or 'sell', value in INR.
 DP is charged per sell leg; two sells on different days pay it twice."""
 if value<=0:return 0.0
 br=min(cc['brokerage_per_order_inr'],value*cc['brokerage_pct_cap']/100)
 txn,sebi=value*cc['exchange_txn_pct']/100,value*cc['sebi_pct']/100
 stamp=value*cc['stamp_buy_pct']/100 if side=='buy' else 0.0
 dp=cc.get('dp_charge_per_sell_inr',0.0) if side=='sell' else 0.0
 return br+value*cc['stt_each_side_pct']/100+txn+sebi+stamp+dp+(br+txn+sebi+dp)*cc['gst_pct']/100

def half_at_2r(t,bars,atr,cfg):
 """Half booked at entry + 2R the first week its high reaches it (before the baseline exit); half rides the baseline.
 Costs: one full-size buy order, then two separate sell orders."""
 a=atr[t['signal_idx']];ep=t['entry_price'];end=t.get('exit_idx') if not t.get('open_at_end') else len(bars)
 if not a:return dict(t)
 tgt=ep+3*a
 hit=next((i for i in range(t['entry_idx'],end) if bars[i]['high']>=tgt),None)
 if hit is None:return dict(t)
 px=max(bars[hit]['open'],tgt) if hit>t['entry_idx'] else tgt
 g1=100*(px/ep-1);Q=cfg['execution']['backtest_notional_inr']/ep;cc=cfg['costs']
 x=dict(t);x.update(partial_exit_week=bars[hit]['week_start'],partial_exit_price=px)
 if t.get('open_at_end'):
  # Realised half (with the full entry order's fees) reported separately; the open half stays unbooked.
  x.update(gross_pct=(g1+t['gross_pct'])/2,net_pct=None,open_half_gross_pct=t['gross_pct'],
   realised_half_net_inr=round(Q/2*(px-ep)-leg_cost('buy',Q*ep,cc)-leg_cost('sell',Q/2*px,cc),2));return x
 cost=leg_cost('buy',Q*ep,cc)+leg_cost('sell',Q/2*px,cc)+leg_cost('sell',Q/2*t['exit_price'],cc)
 g=(g1+100*(t['exit_price']/ep-1))/2
 x.update(gross_pct=g,net_pct=g-100*cost/(Q*ep));return x

def daily_st_exit(t,daily,cfg):
 """Weekly entry, daily exit: next daily open after a daily close below daily Supertrend(10,3), or the weekly baseline."""
 h,l,c=[r['high'] for r in daily],[r['low'] for r in daily],[r['close'] for r in daily]
 st=M.pine_supertrend(h,l,c,3.0,10)[0]
 e=next((j for j,r in enumerate(daily) if r['date']>=t['entry_week']),None)
 if e is None:return dict(t)
 last=None if t.get('open_at_end') else t['exit_week']
 for j in range(e,len(daily)-1):
  if last and daily[j+1]['date']>=last:return dict(t)
  if st[j] is not None and c[j]<st[j]:
   px=daily[j+1]['open'];ep=t['entry_price'];q=cfg['execution']['backtest_notional_inr']/ep
   cost=M.delivery_costs('long',q,ep,px,cfg['costs'])['total'];g=100*(px/ep-1)
   x=dict(t);x.update(exit_price=px,exit_week=daily[j+1]['date'],open_at_end=False,gross_pct=g,net_pct=g-100*cost/(q*ep),
     hold_weeks=round((j+1-e)/5,1));return x
 return dict(t)

def st_only(t,bars,states,cfg):
 """Hold until a completed close below Supertrend; exit next open. Taint covers the whole extended window."""
 def done(x,end):return {**x,'exit_idx':end,'window_tainted':any(states[j].get('flags') for j in range(t['entry_idx'],min(end,len(states)-1)+1))}
 for i in range(t['entry_idx'],len(bars)):
  s=states[i]
  if s['reason']=='WARMUP_AFTER_CA_BREAK':
   return {**done(dict(t) if not t.get('open_at_end') else _mark(t,bars),t.get('exit_idx',len(bars)-1)),'ca_break':True}
  if s['st'] is not None and s['close']<s['st']:
   return done(_close(t,bars,cfg,i+1,bars[i+1]['open']),i+1) if i+1<len(bars) else done(_mark(t,bars),len(bars)-1)
 return done(_mark(t,bars),len(bars)-1)

def short_session(t,daily,cfg):
 """First session in the entry week: open to close. DAILY_CLOSE_PROXY: the daily close stands in for the live 15:20
 first-quote square-off, so this is a different exit from the live rule."""
 d=next((r for r in daily if r['date']>=t['entry_week']),None)
 if d is None or M.iso_monday(M._to_date(d['date'])).isoformat()!=t['entry_week']:return None
 qty=cfg['execution']['backtest_notional_inr']/d['open']
 cost=M.delivery_costs('short',qty,d['open'],d['close'],cfg['costs_intraday'])['total']
 g=100*(1-d['close']/d['open'])
 return {'symbol':t['symbol'],'side':'short','signal_week':t['signal_week'],'entry_week':t['entry_week'],'entry_date':d['date'],
   'entry_price':d['open'],'exit_price':d['close'],'gross_pct':g,'net_pct':g-100*cost/(qty*d['open']),'open_at_end':False,'tainted':t.get('tainted',False),'exit_week':d['date'],'exit_model':SHORT_EXIT_MODEL}

def nifty_regime(cache,cfg,as_of):
 d=observable(P.load(cache,'NIFTY') or [],as_of)
 if not d:return {}
 return {s['week_start']:s['state'] for s in M.weekly_states(weekly(d,as_of),cfg)}

def symbol_trades(sym,daily,cfg,as_of,regime):
 bars=weekly(daily,as_of)
 if len(bars)<80:return []
 states=M.weekly_states(bars,cfg)
 atr=M.pine_atr([b['high'] for b in bars],[b['low'] for b in bars],[b['close'] for b in bars],10)
 out=[];st_busy=-1
 # Live shorts are same-session, so every fresh BEAR week is its own trade and never blocks a long.
 for i in range(1,len(states)-1):
  if states[i+1]['week_start']<START or M.fresh_signal(states,i)!='short':continue
  reg=regime.get(states[i]['week_start'],'UNKNOWN')
  s=short_session({'symbol':sym,'signal_week':states[i]['week_start'],'entry_week':states[i+1]['week_start'],'tainted':bool(states[i+1]['flags'])},daily,cfg)
  if s:
   for v in SHORT:
    if v=='SHORT_NIFTY_BEAR_FILTER' and reg!=M.BEAR:continue
    out.append({**s,'year':s['entry_week'][:4],'nifty_state':reg,'variant':v,'hold_weeks':0})
 for t in M.replay_symbol(sym,bars,cfg):
  if t['entry_week']<START or t['side']!='long':continue
  reg=regime.get(t['signal_week'],'UNKNOWN')
  common={'symbol':sym,'signal_week':t['signal_week'],'entry_week':t['entry_week'],'year':t['entry_week'][:4],'nifty_state':reg,'tainted':t['tainted']}
  if t.get('open_at_end'):t=_mark(t,bars)
  for v in LONG:
   if v=='NIFTY_BULL_FILTER':
    if reg!=M.BULL:continue
    x=dict(t)
   elif v=='BASELINE':x=dict(t)
   elif v=='EXIT_ST_ONLY':
    # One position per symbol: a later baseline entry is skipped while the previous ST-only hold is still open.
    if t['entry_idx']<=st_busy:continue
    x=st_only(t,bars,states,cfg);st_busy=x['exit_idx']
   elif v=='HALF_AT_2R':x=half_at_2r(t,bars,atr,cfg)
   elif v=='DAILY_ST_EXIT':x=daily_st_exit(t,daily,cfg)
   else:x=overlay(t,bars,states,atr,cfg,v)
   ca=x.get('ca_break',False) or x.get('window_tainted',False)
   x={k:x.get(k) for k in ('entry_price','exit_price','exit_week','gross_pct','net_pct','open_at_end','hold_weeks','mfe_pct','giveback_pct','partial_exit_week','partial_exit_price','realised_half_net_inr','open_half_gross_pct')}
   if v not in ('BASELINE','NIFTY_BULL_FILTER'):x['mfe_pct']=x['giveback_pct']=None   # baseline excursions do not apply to other exits
   out.append({**x,**common,'tainted':common['tainted'] or ca,'side':'long','variant':v})
 return out

def block(ts,cutoff=None):
 """Closed, untainted trades. With cutoff, an outcome that exits on/after cutoff is unknown at cutoff: it counts as open."""
 late=lambda t:cutoff is not None and (t.get('exit_week') is None or t['exit_week']>=cutoff)
 c=[t for t in ts if not t['open_at_end'] and not t['tainted'] and t['net_pct'] is not None and not late(t)]
 o=[t for t in ts if t['open_at_end'] or late(t)]
 if not c:return {'n':len(ts),'closed':0,'open':len(o),'open_mean_gross_pct':None}
 w=[t['net_pct'] for t in c if t['net_pct']>0];l=[t['net_pct'] for t in c if t['net_pct']<=0]
 return {'n':len(ts),'closed':len(c),'open':len(o),'win_rate_pct':round(100*len(w)/len(c),2),
  'mean_net_pct':round(statistics.mean(t['net_pct'] for t in c),3),'median_net_pct':round(statistics.median(t['net_pct'] for t in c),3),
  'avg_win_pct':round(statistics.mean(w),3) if w else None,'avg_loss_pct':round(statistics.mean(l),3) if l else None,
  'payoff':round(statistics.mean(w)/-statistics.mean(l),3) if w and l and statistics.mean(l)<0 else None,
  'profit_factor':round(sum(w)/-sum(l),3) if l and sum(l)<0 else None,
  'mean_hold_weeks':round(statistics.mean(t['hold_weeks'] for t in c if t.get('hold_weeks') is not None),1) if any(t.get('hold_weeks') is not None for t in c) else None,
  # With a cutoff, an open/censored trade's gross is a later mark (future information), so it is not reported.
  'open_mean_gross_pct':None if cutoff is not None else round(statistics.mean(t['gross_pct'] for t in o if t['gross_pct'] is not None),3) if any(t['gross_pct'] is not None for t in o) else None}

def _q(xs,p):
 xs=sorted(xs);k=(len(xs)-1)*p;f=int(k);return xs[f]+(xs[min(f+1,len(xs)-1)]-xs[f])*(k-f)

def clustered_diff(a,b,B=2000,seed=20261104,alpha=.05,tests=12):
 """Mean(a) - mean(b) for closed untainted trades, with a bootstrap that resamples whole entry weeks (trades in the same
 week are correlated). Reports a 95% interval and a Bonferroni interval for `tests` inspected variants."""
 ok=lambda t:not t['open_at_end'] and not t['tainted'] and t['net_pct'] is not None
 wk={}
 for g,ts in ((0,a),(1,b)):
  for t in ts:
   if ok(t):wk.setdefault(t['entry_week'],[[],[]])[g].append(t['net_pct'])
 weeks=sorted(wk)
 if not weeks:return None
 def diff(sample):
  s=[0.0,0.0];n=[0,0]
  for w in sample:
   for g in (0,1):s[g]+=sum(wk[w][g]);n[g]+=len(wk[w][g])
  return s[0]/n[0]-s[1]/n[1] if n[0] and n[1] else None
 est=diff(weeks);rng=random.Random(seed);boot=[]
 for _ in range(B):
  d=diff([weeks[rng.randrange(len(weeks))] for _ in weeks])
  if d is not None:boot.append(d)
 if est is None or not boot:return None
 adj=alpha/tests
 return {'diff_mean_net_pct':round(est,3),'weeks':len(weeks),'n_a':sum(len(wk[w][0]) for w in weeks),'n_b':sum(len(wk[w][1]) for w in weeks),
  'ci95':[round(_q(boot,alpha/2),3),round(_q(boot,1-alpha/2),3)],'ci_bonferroni_%d'%tests:[round(_q(boot,adj/2),3),round(_q(boot,1-adj/2),3)],
  'bootstrap':'%d week-cluster resamples, seed %d'%(B,seed)}

def write_rows(out,rows):
 cols=['variant','symbol','side','signal_week','entry_week','exit_week','entry_price','exit_price','gross_pct','net_pct','open_at_end','tainted','nifty_state','hold_weeks',
  'partial_exit_week','partial_exit_price','realised_half_net_inr','open_half_gross_pct']
 buf=io.StringIO();w=csv.writer(buf);w.writerow(cols)
 for r in rows:w.writerow([round(r[c],4) if isinstance(r.get(c),float) else r.get(c) for c in cols])
 data=gzip.compress(buf.getvalue().encode(),mtime=0);(out/'trade_rows.csv.gz').write_bytes(data)
 return hashlib.sha256(data).hexdigest()

def manifest(cache,symbols):
 out=[]
 for s in symbols:
  f=P.cache_file(cache,s)
  if Path(f).exists():
   d=P.load(cache,s) or []
   out.append({'symbol':s,'sha256':hashlib.sha256(Path(f).read_bytes()).hexdigest(),'rows':len(d),
    'first':d[0]['date'][:10] if d else None,'last':d[-1]['date'][:10] if d else None})
 return out

def run(cache,out,cfgpath,symbols=None,as_of=None):
 cfg=json.loads(Path(cfgpath).read_text());as_of=as_of or datetime.now(timezone.utc).isoformat()
 regime=nifty_regime(cache,cfg,as_of);rows=[]
 for s in symbols or [x for x in P.cached_symbols(cache) if x not in P.INDEX]:
  d=observable(P.load(cache,s) or [],as_of)
  if d:rows+=symbol_trades(s,d,cfg,as_of,regime)
 weeks=sorted({r['entry_week'] for r in rows})
 hold=set(time_split(weeks)[1]) if len(weeks)>=2 else set()
 summ={}
 for v in LONG+SHORT:
  ts=[r for r in rows if r['variant']==v]
  summ[v]={'all':block(ts),'earlier70':block([r for r in ts if r['entry_week'] not in hold],min(hold) if hold else None),'later30':block([r for r in ts if r['entry_week'] in hold]),
   'since_2025':block([r for r in ts if r['entry_week']>='2025-01-01']),'last_26_weeks':block([r for r in ts if weeks and r['entry_week']>=weeks[max(0,len(weeks)-26)]]),
   'by_year':{y:block([r for r in ts if r['year']==y]) for y in sorted({r['year'] for r in ts})},
   'by_nifty_state':{k:block([r for r in ts if r['nifty_state']==k]) for k in sorted({r['nifty_state'] for r in ts})}}
 by=lambda v,f=lambda r:True:[r for r in rows if r['variant']==v and f(r)]
 # Two questions, reported separately: filtered vs the trades the filter rejects, and filtered vs the complete baseline.
 comp={'NIFTY_BULL_vs_full_BASELINE':clustered_diff(by('BASELINE',lambda r:r['nifty_state']==M.BULL),by('BASELINE')),
  'NIFTY_BEAR_vs_full_SHORT':clustered_diff(by('SHORT_SAME_SESSION',lambda r:r['nifty_state']==M.BEAR),by('SHORT_SAME_SESSION')),
  'NIFTY_BULL_vs_rest_of_BASELINE':clustered_diff(by('BASELINE',lambda r:r['nifty_state']==M.BULL),by('BASELINE',lambda r:r['nifty_state']!=M.BULL)),
  'NIFTY_BEAR_vs_rest_of_SHORT':clustered_diff(by('SHORT_SAME_SESSION',lambda r:r['nifty_state']==M.BEAR),by('SHORT_SAME_SESSION',lambda r:r['nifty_state']!=M.BEAR)),
  'SHORT_SAME_SESSION_vs_zero':clustered_diff(by('SHORT_SAME_SESSION'),[{'entry_week':w,'net_pct':0.0,'open_at_end':False,'tainted':False} for w in weeks])}
 rep={'status':'EXPLORATORY_PUBLIC_DATA_SURVIVOR_BIASED','experiments':'qtn/backtest/experiments_public_mast.json','variants':len(LONG+SHORT),
  'symbols':len({r['symbol'] for r in rows}),'as_of':as_of,'holdout_start':min(hold) if hold else None,'summary':summ,
  'earlier70_censoring':'outcomes exiting on/after holdout_start are counted open in earlier70','clustered_comparisons':comp,
  'not_promotable':NOT_PROMOTABLE,'short_exit_model':SHORT_EXIT_MODEL,
  'limitations':['Current symbol list: delisted/merged names absent (survivor bias, flatters longs)',
   'Yahoo prices split-adjusted, not dividend-adjusted; Yahoo data quality unverified against NSE bhavcopy',
   'Weekly bars: intra-week order of high/low unknown; stops fill at min(open, stop)',
   'Short exit uses daily close as the 15:20 proxy; same-session shorts on cash equity need intraday margin',
   'Equal-entry trade averages, not portfolio CAGR; no capital or position-count limits',
   'Twelve variants (nine pre-registered, three post-hoc V2): discount the best for multiple testing']}
 out=Path(out);out.mkdir(parents=True,exist_ok=True)
 rep['trade_rows_sha256']=write_rows(out,rows)
 syms=symbols or [x for x in P.cached_symbols(cache)]
 (out/'input_manifest.json').write_text(json.dumps({'cache':str(cache),'as_of':as_of,'files':manifest(cache,list(syms)+(['NIFTY'] if 'NIFTY' not in syms else []))},indent=0))
 rep['input_manifest_sha256']=hashlib.sha256((out/'input_manifest.json').read_bytes()).hexdigest()
 (out/'public_mast_backtest.json').write_text(json.dumps(rep,indent=1))
 return rep,rows
