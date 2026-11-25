"""Chartink alert-stream 2x2 proxy over 21 sessions (2026-09-21 .. 2026-10-21). PRE-REGISTERED 2026-10-22 06:20 IST,
before any outcome was computed. Research only; NOT the live v20 engine (no 3-layer confirmation; alert lists are
Chartink-truncated at 199 symbols).
Universe: NSE EQ with median 5-session turnover >= Rs 10 cr and close >= Rs 50 (788 names, bhavcopies to 2026-10-21).
Entry (confluence.py cells P/C/T/CT): open of the 1m bar starting at the bucket end (causal; skip if none within 2 min).
Common gate (all cells): long entry > session VWAP of completed 1m bars before entry; short < VWAP.
Risk: A = Wilder ATR14 of continuous completed 5m bars before entry; stop = entry -/+ 1.8 A; reject if distance > 3.5%.
Exits, first wins: stop touch on 1m bar (fill at min(stop, open) long / max short, 0.05% slippage; stop before T2 on
the same bar); T2 = 3.4 R touch; breakeven once MFE >= 1% (from the next bar); exit-family alert (long: RISK-OFF;
short: SHORT EXIT) in a later bucket -> open of the bar at that bucket end; 15:20 bar open time exit.
P/L: Rs 1,00,000 notional per trade, 0.20% round-trip cost. One position per symbol/side/day."""
import json,gzip,sys,collections,random,statistics
from datetime import datetime,timedelta
sys.path.insert(0,sys.argv[3])
import confluence as CF
ev=sys.argv[1]; bars_path=sys.argv[2]
raw=json.loads(gzip.decompress(open(bars_path,'rb').read()))
by=CF.load(ev)
exit_alerts=collections.defaultdict(list)   # (day,sym,side) -> bucket ends
for (day,sym),bk in by.items():
    for be,f in bk.items():
        if 'RISK-OFF / LONG EXIT STATE' in f: exit_alerts[(day,sym,'long')].append(be)
        if 'SHORT EXIT (COVER EXIT)' in f: exit_alerts[(day,sym,'short')].append(be)
bars={}
for sym,v in raw.items():
    rows=sorted(v['rows'],key=lambda r:r[0])
    bars[sym]=[(datetime.fromisoformat(r[0]).replace(tzinfo=None),r[1],r[2],r[3],r[4],r[5]) for r in rows]
def m5_atr(b):
    agg=collections.OrderedDict()
    for t,o,h,l,c,v in b:
        k=t.replace(minute=(t.minute//5)*5)
        if k not in agg: agg[k]=[o,h,l,c]
        else: a=agg[k]; a[1]=max(a[1],h); a[2]=min(a[2],l); a[3]=c
    out={}; atr=None; prev=None; n=0; trs=[]
    for k,(o,h,l,c) in agg.items():
        tr=h-l if prev is None else max(h-l,abs(h-prev),abs(l-prev)); prev=c; n+=1
        if n<=14: trs.append(tr); atr=sum(trs)/len(trs) if n==14 else None
        else: atr=(atr*13+tr)/14
        out[k+timedelta(minutes=5)]=atr     # value usable from the end of that 5m bar
    return out
ATR={s:m5_atr(b) for s,b in bars.items()}
idx={s:{t:i for i,(t,*_) in enumerate(b)} for s,b in bars.items()}
CUM={}
for s_,b in bars.items():
    acc=[]; pv=vv=0.0; d=None
    for t,o,h,l,c,v in b:
        if t.date()!=d: pv=vv=0.0; d=t.date()
        acc.append((pv,vv)); pv+=(h+l+c)/3*v; vv+=v
    CUM[s_]=acc
def simulate(day,sym,side,E):
    b=bars.get(sym); 
    if not b: return None,'NO_DATA'
    s=1 if side=='long' else -1; ix=idx[sym]
    i=next((ix[E+timedelta(minutes=k)] for k in range(3) if E+timedelta(minutes=k) in ix),None)
    if i is None or b[i][0].date().isoformat()!=day: return None,'NO_PRICE'
    entry=b[i][1]
    pv,vv=CUM[sym][i]          # completed bars of this session before bar i
    if not vv: return None,'NO_VWAP'
    if s*(entry-pv/vv)<=0: return None,'VWAP_GATE'
    k5=b[i][0].replace(minute=(b[i][0].minute//5)*5)
    A=ATR[sym].get(k5)                     # ATR of 5m bars that ended at/before the entry bar start
    if not A: return None,'NO_ATR'
    stop=entry-s*1.8*A; R=abs(entry-stop)
    if R/entry*100>3.5: return None,'STOP_TOO_WIDE'
    t2=entry+s*3.4*R; mfe=0.0; be_armed=False
    exits=sorted(x for x in exit_alerts.get((day,sym,side),[]) if x>E)
    for t,o,h,l,c,v in b[i:]:
        if t.date().isoformat()!=day: break
        if t.strftime('%H:%M')>='15:20': return (o,'TIME'),None
        if exits and t>=exits[0]: return (o,'EXIT_FAMILY'),None
        if be_armed: stop=max(stop,entry) if s==1 else min(stop,entry)
        adverse=l if s==1 else h; fav=h if s==1 else l
        if (adverse<=stop if s==1 else adverse>=stop):
            fill=min(stop,o) if s==1 else max(stop,o); return (fill*(1-s*0.0005),'STOP'),None
        if (fav>=t2 if s==1 else fav<=t2): return (t2,'T2'),None
        mfe=max(mfe,s*(fav/entry-1)*100)
        if mfe>=1.0: be_armed=True
    return (b[-1][4],'DATA_END'),None
res={}; reasons={}
liquid=set(bars)
for cell,(merge,start) in CF.CELLS.items():
    e=CF.entries(by,merge,start); out=[]; rc=collections.Counter()
    for (day,sym,side),E in e.items():
        if sym not in liquid: rc['NOT_LIQUID_UNIVERSE']+=1; continue
        x,why=simulate(day,sym,side,E)
        if why: rc[why]+=1; continue
        exitp,reason=x; s=1 if side=='long' else -1
        entry=bars[sym][next(idx[sym][E+timedelta(minutes=k)] for k in range(3) if E+timedelta(minutes=k) in idx[sym])][1]
        g=s*(exitp/entry-1)*100; pnl=100000*(g/100)-200
        out.append(dict(day=day,sym=sym,side=side,entry_time=E.isoformat(),gross_pct=round(g,4),pnl=round(pnl,2),reason=reason))
    res[cell]=out; reasons[cell]=dict(rc)
days=sorted({t['day'] for c in res.values() for t in c})
def per_day(c): 
    d=collections.defaultdict(float)
    for t in res[c]: d[t['day']]+=t['pnl']
    return [d[x] for x in days]
summ={}
for c in res:
    ts=res[c]; pd=per_day(c)
    summ[c]=dict(trades=len(ts),long=sum(t['side']=='long' for t in ts),short=sum(t['side']=='short' for t in ts),
      win=sum(t['pnl']>0 for t in ts),loss=sum(t['pnl']<=0 for t in ts),net_pnl=round(sum(t['pnl'] for t in ts)),
      net_per_trade=round(statistics.mean([t['pnl'] for t in ts]),1) if ts else None,
      gross_pct_mean=round(statistics.mean([t['gross_pct'] for t in ts]),4) if ts else None,
      positive_days=sum(x>0 for x in pd),days=len(days),worst_day=round(min(pd)),best_day=round(max(pd)),
      exit_mix=dict(collections.Counter(t['reason'] for t in ts)),filtered=reasons[c])
P,C,T,CT=(per_day(c) for c in ('P','C','T','CT'))
credit=[(c+ct-p-t)/2 for p,c,t,ct in zip(P,C,T,CT)]; time_=[(t+ct-p-c)/2 for p,c,t,ct in zip(P,C,T,CT)]
rnd=random.Random(20261022)
def boot(x,n=5000):
    m=[statistics.mean(rnd.choices(x,k=len(x))) for _ in range(n)]; m.sort(); return [round(m[int(.025*n)]),round(m[int(.975*n)])]
eff=dict(credit_merge_main_effect_per_day=dict(mean=round(statistics.mean(credit)),ci95_dayblock=boot(credit),days_positive=sum(x>0 for x in credit)),
         time_0945_main_effect_per_day=dict(mean=round(statistics.mean(time_)),ci95_dayblock=boot(time_),days_positive=sum(x>0 for x in time_)))
per_trade={c:{s:round(statistics.mean([t['pnl'] for t in res[c] if t['side']==s]),1) for s in ('long','short') if any(t['side']==s for t in res[c])} for c in res}
json.dump(res,open(sys.argv[4].replace(".json","_trades.json"),"w")); json.dump(dict(days=days,summary=summ,effects=eff,per_trade_by_side=per_trade,per_day={c:dict(zip(days,[round(x) for x in per_day(c)])) for c in res}),open(sys.argv[4],'w'),indent=1)
for c,s in summ.items(): print(c,{k:v for k,v in s.items() if k not in('filtered',)})
print(json.dumps(eff)); print(per_trade)
