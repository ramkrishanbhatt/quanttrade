"""Read-only replay of alternative EXIT rules on recorded entries (research only; no ledger, rule or UI change).

Entries are taken as recorded (v20.0 / v20.1 architecture_calls and early-gainer-v0 calls); only the exit differs.
Every variant walks the same captured dashboard LTP path strictly after entry, so the comparison is like for like.
LTP-only (no bar wicks), exit booked at the observed LTP. Calls without a 15:20 quote are UNRESOLVED and marked at
their last in-market quote in every variant alike.
Usage (after market close; run early_gainer_shadow.py for the session first): python3 exit_variant_replay.py --session 2026-10-16 --session 2026-10-19
"""
import argparse,collections,json,sqlite3,statistics
from pathlib import Path
import early_gainer_shadow as eg
from research_policy import number
ROOT=Path(__file__).resolve().parent

LADDER=((2,.5),(4,.65),(6,.75),(8,.85))  # (peak gain %, share of peak locked)
VARIANTS={
    'A current (VWAP-1.8xATR15 trail, BE at +1%, T2 3.4R)':dict(),
    'B daily-ATR trail (early-gainer-v0)':dict(atr_trail=True),
    'C A + profit-lock ladder':dict(ladder=LADDER),
    'D A + seller-flow fade exit (5m ratio<0.7 while >=+1.5%)':dict(flow=(1.5,.7)),
    'E A + book half at +3%':dict(partial=(3,.5)),
    'F A + ladder + flow fade':dict(ladder=LADDER,flow=(1.5,.7)),
    'G A + tight trail peak-0.5% once peak>=3%':dict(tight=(3,.5)),
}

def walk(side,entry,t0,stop,t2,path,v,atr_d=None,cfg=None):
    """Returns (return %, closed, reason, peak %, exit hh:mm)."""
    s=1 if side=='long' else -1;peak=0.0;last=None;booked=0.0;left=1.0
    if v.get('atr_trail'):stop=entry-s*atr_d;t2=None
    for cap,row in path:
        q=number(row.get('ltp'))
        if cap<=t0 or q is None or q<=0 or eg.hhmm(cap)>'15:30':continue
        g=s*(q/entry-1)*100
        def done(reason):return (booked+left*g,True,reason,max(peak,g),eg.hhmm(cap))
        if eg.hhmm(cap)>='15:20':return done('TIME')
        if s*(q-stop)<=0:return done('STOP')
        if t2 is not None and s*(q-t2)>=0:return done('T2')
        if v.get('flow') and g>=v['flow'][0]:
            r=number(row.get('5m buy/sell qty ratio'))
            if r is not None and r>=0 and (r<v['flow'][1] if s==1 else r>1/v['flow'][1]):return done('FLOW')
        if v.get('partial') and left==1.0 and g>=v['partial'][0]:booked=v['partial'][1]*g;left=1-v['partial'][1]
        peak=max(peak,g);last=(cap,g)
        cands=[stop]
        if v.get('atr_trail'):
            if s*(entry*(1+s*peak/100)-entry)>=atr_d:cands.append(entry*(1+s*peak/100)-s*atr_d)
        else:
            vw,a=number(row.get('15m vwap')),number(row.get('15m avg true range'))
            if vw and a and a>0 and s*(q-(vw-s*1.8*a))>0:cands.append(vw-s*1.8*a)
            if peak>=1:cands.append(entry)
        if v.get('tight') and peak>=v['tight'][0]:cands.append(entry*(1+s*(peak-v['tight'][1])/100))
        for lvl,share in v.get('ladder',()):
            if peak>=lvl:cands.append(entry*(1+s*share*peak/100))
        stop=max(cands) if s==1 else min(cands)  # tightens only
    if last is None:return None
    return (booked+left*last[1],False,'UNRESOLVED',peak,eg.hhmm(last[0]))

def entries(db,session,quotes_for):
    cfg={h:json.loads(c)['version'] for h,c in db.execute('SELECT hash,config_json FROM architecture_configs')}
    out=[]
    for h,side,sym,p in db.execute('SELECT hash,side,symbol,payload FROM architecture_calls WHERE session=?',(session,)):
        c=json.loads(p);out.append(dict(set=cfg.get(h,'?').split('-2026')[0],side=side,symbol=sym,entry=c['entry_ltp'],t0=c['entry_time'],stop=c['initial_stop'],t2=c.get('target2')))
    f=ROOT/'output'/'research_early_gainer_v0'/f'{session}.json'
    if f.exists():
        for r in json.loads(f.read_text())['sides']['long']['records']:
            if r['status']=='CALL':
                e=r['entry_price'];out.append(dict(set='early-gainer-v0',side='long',symbol=r['symbol'],entry=e,t0=r['entry_utc'],stop=e-r['atr'],t2=None,atr=r['atr']))
    return out

def load_paths(db,session,symbols):
    from datetime import datetime,timedelta
    from zoneinfo import ZoneInfo
    start=datetime.fromisoformat(session).replace(tzinfo=ZoneInfo('Asia/Kolkata'))
    lo,hi=(x.astimezone(ZoneInfo('UTC')).isoformat() for x in (start.replace(hour=9,minute=15),start.replace(hour=15,minute=31)))
    paths=collections.defaultdict(dict)
    for cap,sym,cols in db.execute('SELECT captured_at_utc,symbol,columns_json FROM dashboard_row_history WHERE captured_at_utc>=? AND captured_at_utc<=? ORDER BY captured_at_utc,id',(lo,hi)):
        if sym in symbols and cap not in paths[sym]:paths[sym][cap]=eg.lower(json.loads(cols))
    return {s:sorted(p.items()) for s,p in paths.items()}

def stats(res):
    big=[x for x in res if x[3]>=8]
    r=[x[0] for x in res];closed=[x for x in res if x[1]];give=[x[3]-x[0] for x in res if x[3]>=3]
    return dict(n=len(r),closed=len(closed),win_pct=round(100*sum(x>0 for x in r)/len(r),1) if r else None,
                mean_pct=round(statistics.mean(r),2) if r else None,median_pct=round(statistics.median(r),2) if r else None,
                peak3_n=len(give),peak3_mean_giveback_pct=round(statistics.mean(give),2) if give else None,
                peak8_n=len(big),peak8_booked=[round(x[0],2) for x in big],peak8_peak=[round(x[3],2) for x in big],
                exits=dict(collections.Counter(x[2] for x in res)))

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--db',default=str(ROOT/'quanttrade_evidence.sqlite3'));ap.add_argument('--session',action='append',required=True)
    ap.add_argument('--out',help='default: output/exit_variant_replay_<sessions>.json');a=ap.parse_args()
    a.out=a.out or str(ROOT/'output'/f"exit_variant_replay_{'_'.join(sorted(a.session))}.json")
    db=sqlite3.connect(f'file:{a.db}?mode=ro',uri=True);db.execute('PRAGMA query_only=ON')
    report={};flow_times=collections.Counter()
    for session in a.session:
        es=entries(db,session,None)
        if not any(e['set']=='early-gainer-v0' for e in es):
            print(f"{session}: no early-gainer-v0 output; run first: python3 early_gainer_shadow.py --session {session}")
        if not es:print(f"{session}: no recorded entries (session not traded/captured yet?) - skipped");continue
        paths=load_paths(db,session,{e['symbol'] for e in es})
        for e in es:
            for name,v in VARIANTS.items():
                if name.startswith('B') and e['set']!='early-gainer-v0' and 'atr' not in e:continue
                r=walk(e['side'],e['entry'],e['t0'],e['stop'],e['t2'],paths.get(e['symbol'],[]),v,e.get('atr'))
                if r is None:continue
                report.setdefault(e['set'],{}).setdefault(name,[]).append(r)
                if name.startswith('D') and r[2]=='FLOW':flow_times[r[4][:4]+'0']+=1
    out={k:{n:stats(v) for n,v in d.items()} for k,d in report.items()}
    out['_flow_exit_times_ist']=dict(sorted(flow_times.items()));out['_ladder']=LADDER;out['_sessions']=a.session
    if not report:raise SystemExit('Nothing to replay; no file written.')
    Path(a.out).write_text(json.dumps(out,indent=1));print('Written',a.out)
    for k,d in out.items():
        if k.startswith('_'):continue
        print('\n##',k)
        for n,s in d.items():print(f"  {n[:58]:58} n={s['n']:3} closed={s['closed']:3} win={s['win_pct']}% mean={s['mean_pct']}% median={s['median_pct']}% peak>=3%: n={s['peak3_n']} giveback={s['peak3_mean_giveback_pct']} peak>=8% booked={s['peak8_booked']} of {s['peak8_peak']} {s['exits']}")
    print('\nflow exits by IST 10-min bucket:',out['_flow_exit_times_ist'])

if __name__=='__main__':main()
