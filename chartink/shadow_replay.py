"""Point-in-time replay of today's stored evaluations under rule variants (paper only, read-only on a DB copy).

Uses the real engine code (alert_first_strategy.evaluate, architecture_strategy.advance). Entries only from an
observation where the variant qualifies; exits only from later captured observations (wick stop / T2 / exit-family /
time). Positions still open at the last observation are reported as UNRESOLVED and marked at the last seen price.
P/L assumes Rs 1,00,000 notional per trade and ~0.20% round-trip cost (brokerage, STT, exchange, GST, stamp, slippage).
Usage: python3 shadow_replay.py --db <copy.sqlite3> --session 2026-10-16
"""
import argparse,copy,json,math,re,sqlite3,statistics,collections
from datetime import datetime,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from alert_first_strategy import evaluate,excluded_instruments,universe_excluded,is_early
from architecture_strategy import advance
from research_policy import number
from evidence_budget import assert_poll_complete
IST=ZoneInfo('Asia/Kolkata');ROOT=Path(__file__).resolve().parent
NOTIONAL=100000.0;COST=0.0020

def variants(base):
    def v(name,**ch):
        c=copy.deepcopy(base);c['_name']=name;c['_x']={}
        for k,val in ch.items():
            if k.startswith('x_'):c['_x'][k[2:]]=val
            else:
                cur=c;parts=k.split('__')
                for p in parts[:-1]:cur=cur[p]
                cur[parts[-1]]=val
        return c
    return [
        v('V0 baseline v20.0'),
        v('V1 any-two groups (v19.11 logic)',alert_first__strict_layers=False),
        v('V2 V1 + Volume Blast within 15m',alert_first__strict_layers=False,x_vb_window=15),
        v('V3 V2 + stop<=3.5% ext<=3%',alert_first__strict_layers=False,x_vb_window=15,architecture__maximum_stop_distance_pct=3.5,architecture__maximum_trigger_extension_pct=3),
        v('V4 V3 + liquidity on 20d avg turnover',alert_first__strict_layers=False,x_vb_window=15,architecture__maximum_stop_distance_pct=3.5,architecture__maximum_trigger_extension_pct=3,x_liq20=True),
        v('V5 strict, no ratio gate, VB 15m, wider safety, liq20',x_no_ratio=True,x_vb_window=15,architecture__maximum_stop_distance_pct=3.5,architecture__maximum_trigger_extension_pct=3,x_liq20=True),
        v('V7 v20 strict + liquidity on 20d turnover only',x_liq20=True),
        v('V8 v20 strict + wider safety only (3.5%/3%)',architecture__maximum_stop_distance_pct=3.5,architecture__maximum_trigger_extension_pct=3),
        v('V9 v20 strict + VB 15m only',x_vb_window=15),
        v('V10 v20 strict + liq20 + VB15 + ST',x_liq20=True,x_vb_window=15,x_supertrend=True),
        v('V6 V4 + structure needs ST too (all 3)',alert_first__strict_layers=False,x_vb_window=15,architecture__maximum_stop_distance_pct=3.5,architecture__maximum_trigger_extension_pct=3,x_liq20=True,x_supertrend=True),
    ]

def lower(d):return {str(k).strip().lower():v for k,v in (d or {}).items()}

def load(db,session):
    start=datetime.fromisoformat(session).replace(tzinfo=IST).astimezone(ZoneInfo('UTC')).isoformat()
    # Reads every session from `session` on, one row per poll; blocked on deduplicated data until tested on it.
    assert_poll_complete(db,'architecture_evaluations',session)
    obs=collections.defaultdict(list)
    for o,side,sym,p in db.execute('SELECT observed,side,symbol,payload FROM architecture_evaluations WHERE observed>=? ORDER BY observed',(start,)):
        obs[o].append((side,sym,json.loads(p)))
    prices=collections.defaultdict(dict)  # symbol -> captured -> (row, families)
    for cap,sym,fam,cols in db.execute('SELECT captured_at_utc,symbol,scanner_family,columns_json FROM dashboard_row_history WHERE captured_at_utc>=? ORDER BY captured_at_utc',(start,)):
        r=prices[sym].get(cap)
        if r is None:prices[sym][cap]=r=[lower(json.loads(cols)),set()]
        r[1].add(fam)
    vb=collections.defaultdict(list)
    for sym,fam,trig,fc in db.execute("SELECT symbol,family,triggered,first_captured FROM captured_alert_baseline WHERE session=?",(session,)):
        vb[(sym,fam)].append((trig,fc))
    return obs,prices,vb

def blast_recent(vb,sym,side,observed,minutes):
    fam='VOLUME BLAST DETECTOR' if side=='long' else 'EXHAUSTION + SELLER DOMINANCE DETECTOR'
    now=datetime.fromisoformat(observed)
    return any(fc<=observed and 0<=(now-datetime.fromisoformat(t)).total_seconds()<=minutes*60 for t,fc in vb.get((sym,fam),[]))

def qualifies(cfg,side,sym,p,observed,vb,master):
    x=cfg['_x'];row=p.get('technical') or {};q=number(row.get('ltp'))
    a=p.get('assessment',{});fams=list(p.get('families',[]))+list(p.get('supporting_families',[]))
    bull=set(cfg['alert_first']['bullish_primary']);bear=set(cfg['alert_first']['bearish_primary']);fs=set(fams)
    bucket=dict(families=fams,primary=p.get('families',[]),primary_count=len(p.get('families',[])),support_path=False,
                conflict=bool(fs&bear) if side=='long' else len(fs&bull)>=2,bucket=p.get('latest_confluence'))
    if x.get('vb_window') and blast_recent(vb,sym,side,observed,x['vb_window']):
        bucket['families']=fams+['VOLUME BLAST DETECTOR' if side=='long' else 'EXHAUSTION + SELLER DOMINANCE DETECTOR']
    e=evaluate(row,bucket,side,cfg,observed)
    if e['classification']=='REJECT':return None,'REJECT'
    g=e['groups']
    if x.get('no_ratio'):ok=g['STRUCTURE']=='PASS' and g['PARTICIPATION']=='PASS'
    else:ok=bool(e.get('confirmed'))
    if x.get('supertrend') and not is_early(observed,cfg):
        st=number(row.get('15m supertrend(7,3)'));sign=1 if side=='long' else -1
        ok=ok and st is not None and q is not None and sign*(q-st)>0
    if not ok:return None,'NOT_CONFIRMED'
    if universe_excluded(sym,cfg,master):return None,'UNIVERSE'
    if q is None or q<=0:return None,'QUOTE'
    if not a.get('alert_coverage',{}).get('complete'):return None,'COVERAGE'
    if x.get('liq20'):
        v20=number(row.get('daily avg vol 20d'))
        if v20 is None or v20*q<1e8:return None,'LIQUIDITY'
    else:
        cfgl=cfg['universe'].get('liquidity',{})
        if cfgl.get('enabled'):
            v=number(row.get('daily volume'))
            if v is None or not (v>=cfgl['minimum_daily_volume_shares'] or v*q>=cfgl['minimum_turnover_rupees']):return None,'LIQUIDITY'
    lim=cfg['architecture'];sign=1 if side=='long' else -1;early=is_early(observed,cfg)
    if early:stop=number(row.get('5m low' if side=='long' else '5m high'))
    else:
        vw,atr=number(row.get('15m vwap')),number(row.get('15m avg true range'))
        stop=vw-sign*atr*(lim['zone_atr_multiple']+lim['stop_atr_multiple']) if vw is not None and atr else None
    anchor=number(row.get(('5m high' if side=='long' else '5m low') if early else ('prev 15m high' if side=='long' else 'prev 15m low')))
    risk=sign*(q-stop) if stop else None
    if not (risk and stop>0 and 0<risk/q*100<=lim['maximum_stop_distance_pct'] and anchor and max(0,sign*(q/anchor-1)*100)<=lim['maximum_trigger_extension_pct']):return None,'ENTRY_SAFETY'
    age=cfg['alert_first'].get('maximum_entry_confluence_age_minutes')
    if age and p.get('latest_confluence') and (datetime.fromisoformat(observed)-datetime.fromisoformat(p['latest_confluence'])).total_seconds()>age*60:return None,'TOO_OLD'
    if datetime.fromisoformat(observed).astimezone(IST).strftime('%H:%M')>=cfg[side]['last_new_call_ist']:return None,'CUTOFF'
    r=lim['target_r_multiples']
    return dict(side=side,symbol=sym,entry_ltp=q,entry_time=observed,initial_stop=stop,trailing_stop=stop,target1=q+sign*risk*r[0],target2=q+sign*risk*r[1],
                trailing_history=[],mfe_pct=0,mae_pct=0,exit_families=cfg[side]['exit_families'],return_frozen=False,last_observed_capture=observed,risk_pct=risk/q*100),'CALL'

def run_variant(cfg,obs,prices,vb,master):
    calls={};reasons=collections.Counter()
    for observed in sorted(obs):
        for side,sym,p in obs[observed]:
            if (side,sym) in calls:continue
            c,why=qualifies(cfg,side,sym,p,observed,vb,master);reasons[why]+=1
            if c:calls[(side,sym)]=c
    out=[]
    for (side,sym),c in calls.items():
        last=None
        for cap,(row,fams) in sorted(prices.get(sym,{}).items()):
            if cap<=c['entry_time']:continue
            c=advance(c,number(row.get('ltp')),cap,row,sorted(fams),cfg['architecture']);last=cap
            if c.get('return_frozen'):break
        g=c.get('gain_since_entry_pct',0.0) if c.get('return_frozen') else c.get('market_since_entry_pct',0.0)
        qty=math.floor(NOTIONAL/c['entry_ltp']) if c['entry_ltp']>0 else 0
        pnl=qty*c['entry_ltp']*(g/100)-NOTIONAL*COST if qty else 0.0
        out.append(dict(symbol=sym,side=side,entry=c['entry_time'],frozen=bool(c.get('return_frozen')),status=c.get('lifecycle_status','OPEN'),gain_pct=g,pnl=pnl,qty=qty,last_seen=last))
    return out,reasons

def summarise(name,res):
    closed=[r for r in res if r['frozen']];openr=[r for r in res if not r['frozen']]
    tot=sum(r['pnl'] for r in res)
    wins=sum(1 for r in closed if r['pnl']>0)
    return dict(variant=name,calls=len(res),long=sum(r['side']=='long' for r in res),short=sum(r['side']=='short' for r in res),
        closed=len(closed),closed_win_rate=round(wins/len(closed)*100,1) if closed else None,closed_pnl=round(sum(r['pnl'] for r in closed)),
        open_marked_pnl=round(sum(r['pnl'] for r in openr)),total_pnl_after_costs=round(tot),avg_pnl_per_trade=round(tot/len(res)) if res else 0,
        median_gain_pct=round(statistics.median([r['gain_pct'] for r in res]),2) if res else None,gross_pnl=round(tot+len(res)*NOTIONAL*COST),resolved_share=round(len(closed)/len(res),2) if res else None)

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--db',required=True);ap.add_argument('--session',required=True);ap.add_argument('--out',default='output/shadow_replay.json')
    a=ap.parse_args();db=sqlite3.connect(f'file:{a.db}?mode=ro',uri=True)
    base=json.loads((ROOT/'rules.json').read_text());master=excluded_instruments(base)
    obs,prices,vb=load(db,a.session);print('observations',len(obs),'symbols with prices',len(prices))
    rows=[];detail={}
    for cfg in variants(base):
        res,reasons=run_variant(cfg,obs,prices,vb,master);s=summarise(cfg['_name'],res);s['first_blocker_counts']=dict(reasons.most_common(6));rows.append(s);detail[cfg['_name']]=res
        print(json.dumps({k:v for k,v in s.items() if k!='first_blocker_counts'}))
    Path(a.out).parent.mkdir(exist_ok=True);Path(a.out).write_text(json.dumps(dict(summary=rows,detail=detail,assumptions=dict(notional=NOTIONAL,round_trip_cost=COST,exits='wick stop/T2, exit families, 15:20; open = marked at last seen price')),indent=1,default=str))
if __name__=='__main__':main()
