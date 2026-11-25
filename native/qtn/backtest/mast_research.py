"""Paired, next-week-open MAST research; no live book or broker instantiated."""
import json, statistics, gzip
from datetime import date
from pathlib import Path
from qtn import mast_core as M
from .data import load_gz,digest,time_split

def challenger(trade,bars,cfg,mode):
    """Same baseline entry, never an extra re-entry; weekly trail becomes valid NEXT week."""
    t=dict(trade); e=t['entry_idx']; end=t.get('exit_idx',len(bars)-1)
    atr=M.pine_atr([b['high'] for b in bars],[b['low'] for b in bars],[b['close'] for b in bars],10)
    a=atr[t['signal_idx']]; risk=1.5*a if a else None
    stop=None; peak=t['entry_price']; exitidx=None; price=None
    for i in range(e,end+1):
        b=bars[i]
        # Baseline exit is at this week's OPEN: do not use its subsequent range.
        if i==t.get('exit_idx'):
            break
        if mode=='TRAIL_1R_1P5ATR' and stop is not None and b['low']<=stop:
            price=min(b['open'],stop);exitidx=i;break
        if mode=='TIME_8W' and i-e>=8:
            price=b['open'];exitidx=i;break
        peak=max(peak,b['close'])
        if mode=='TRAIL_1R_1P5ATR' and risk and b['close']>=t['entry_price']+risk and atr[i]:
            candidate=peak-1.5*atr[i]
            if candidate<b['close']:stop=max(stop or float('-inf'),candidate)
    if exitidx is not None:
        t.update(exit_idx=exitidx,exit_week=bars[exitidx]['week_start'],exit_price=price,open_at_end=False,exit_pending=False)
        # No MFE claim: weekly stop ordering unknown. A stop at open excludes bar range.
        g=100*(price/t['entry_price']-1);qty=cfg['execution']['backtest_notional_inr']/t['entry_price']
        cost=M.delivery_costs('long',qty,t['entry_price'],price,cfg['costs'])['total']
        t.update(gross_pct=g,net_pct=g-100*cost/(qty*t['entry_price']),hold_weeks=exitidx-e)
    t['variant']=mode
    return t

def block(ts):
    closed=[t for t in ts if not t['open_at_end'] and not t['tainted']]
    return {'n':len(ts),'closed_clean':len(closed),'open':sum(t['open_at_end'] for t in ts),'tainted':sum(t['tainted'] for t in ts),
        'mean_net_closed_trade_pct':statistics.mean(t['net_pct'] for t in closed) if closed else None,
        'net_win_rate_pct':100*sum(t['net_pct']>0 for t in closed)/len(closed) if closed else None,
        'note':'Equal-entry trade averages; NOT CAGR, account return or portfolio drawdown. Open marks not booked.'}

def run(root,out):
    root=Path(root);cache=root/'data/mast_weekly/weekly_bars_latest.json.gz'; cfgpath=next((root/'rules/staging_mast_weekly').glob('*.json'))
    cfg=json.loads(cfgpath.read_text());raw=load_gz(cache);rows=[]
    for sym,bs in sorted(raw['bars'].items()):
        bars=M.completed_weeks(bs,raw['as_of'])
        for t in M.replay_symbol(sym,bars,cfg):
            if t['side']!='long' or t['entry_week']<'2023-11-03':continue
            for mode in ['BASELINE','TRAIL_1R_1P5ATR','TIME_8W']:
                x=dict(t) if mode=='BASELINE' else challenger(t,bars,cfg,mode)
                x['variant']=mode;x['year']=x['entry_week'][:4];x['market_regime']='UNKNOWN_NO_ASOF_BENCHMARK'
                if x['open_at_end']:x['net_pct']=None
                rows.append(x)
    train,test=time_split([t['entry_week'] for t in rows]);hold=set(test)
    def before_cutoff(t):
        z=dict(t)
        if z.get('exit_week','9999')>=test[0]:z.update(open_at_end=True,net_pct=None)
        return z
    summary={}
    baseline_closed={(u['symbol'],u['entry_week']) for u in rows if u['variant']=='BASELINE' and not u['open_at_end'] and not u['tainted']}
    for mode in ['BASELINE','TRAIL_1R_1P5ATR','TIME_8W']:
        ts=[t for t in rows if t['variant']==mode];summary[mode]={
          'all':block(ts),'earlier70':block([before_cutoff(t) for t in ts if t['entry_week'] not in hold]),
          'later30':block([t for t in ts if t['entry_week'] in hold]),
          'baseline_closed_paired':block([t for t in ts if (t['symbol'],t['entry_week']) in baseline_closed]),
          'by_entry_year':{y:block([t for t in ts if t['year']==y]) for y in sorted({t['year'] for t in ts})}}
    rep={'status':'EXPLORATORY_SURVIVOR_BIASED','universe':'Available cache symbols, not historical membership',
      'cache_sha256':digest(cache),'config_sha256':digest(cfgpath),'variants':3,'window':'entries from 2023-11-03 through cache end',
      'shorts':'NOT_REPLAYED: weekly OHLC cannot price the entry session at 15:20; no substitution of daily close.',
      'market_regimes':'NOT_AVAILABLE: no verified historical benchmark regime series supplied',
      'split':'latest 30% unique entry weeks; retrospective partition, not pristine holdout (history was already reviewed); earlier outcomes crossing cutoff censored',
      'holdout_start':test[0],'summary':summary,'trades':rows,
      'limitations':['Next-week open is a quote proxy, session/holiday opening timestamp unavailable in weekly cache',
        'Production baseline costs reused as indicative; no additional slippage in these paired weekly variants',
        'Corporate-action/data-gap exclusions cause selection bias; counts shown, no fund-performance claim',
        'Time/trail exit may be later than perfect tick exit; weekly wicks have unknown order',
        'No live promotion; three pre-registered variants including baseline']}
    with gzip.open(Path(out,'mast_trades.json.gz'),'wt') as f:json.dump(rows,f)
    Path(out,'mast_backtest.json').write_text(json.dumps({k:v for k,v in rep.items() if k!='trades'},indent=2));return rep
