"""Independent reproduction of GPT's ORIGINAL IB-context long candidate + component tests. PRE-REGISTERED 2026-10-22 ~11:00 IST.
Universe: 788 liquid NSE EQ for BOTH eras (common universe; membership as of 2026-10-21 = retrospective); robustness subset =
NIFTY 500 core (497) to approximate GPT's 500-symbol cache. Eras analysed SEPARATELY (definitions differ: original IB = 15m
trend + 15m/daily volume + AccDist; modified IB = executed-flow). Tags as confluence_study.py; bucket = 5m bucket end E.
Templates (LONG; bucket must not contain RO or EX):
  IB_ANY   : IB in bucket                       IB_PLUS : IB + >=1 of {BO,EM,SA,VB}
  IB_ONLY  : IB and none of {BO,EM,SA,VB}       OTHER2  : >=2 of {BO,EM,SA,VB}, no IB (control)
Gates: NONE ; V = entry > session VWAP (completed minutes) ; Q = V + last completed 5m candle green + developed day-range
location >= 0.60 + (entry - VWAP) <= 1.5 x ATR5.
Entry: open of the 1m bar starting at E+1 min (GPT latency proxy). Stop 1.8 x ATR14(5m) completed; reject stop > 2%.
Exits: FIXED = stop or 15:20 open; TRAIL = FIXED + at each completed 5m boundary stop = max(stop, VWAP15 - 1.8 x ATR5), VWAP15 =
cumulative session VWAP at the last completed 15m boundary (session VWAP before 09:30). Stop tested on 1m bars from the next bar.
Costs: 5 bps slippage each side + 0.20% charge. First qualifying bucket per symbol/day per template, 09:20 <= E < 14:00.
Reported: n, win%, mean, median, profit factor, day-block bootstrap 95% CI, mean without the 3 largest winners.
Exploratory (labelled): market breadth regime at entry = share of the 788 above previous close (UP >= 0.60, DOWN <= 0.40)."""
import json,gzip,sys,collections,statistics,random
from datetime import datetime,timedelta
W=sys.argv[1]; CACHE=sys.argv[2]; OUT=sys.argv[3]; CORE=set(json.load(open(sys.argv[4]))['members'][i]['symbol'] for i in range(len(json.load(open(sys.argv[4]))['members'])))
_src=open(W+'/confluence_study.py').read().split('W=sys.argv[1]; OUT=sys.argv[2]')[1].split("rules=[]")[0].replace("sys.argv[3]","CACHE_DIR")
CACHE_DIR=CACHE; exec(_src)
OTHERS={'BO','EM','SA','VB'}
# breadth per minute (share above prev close), computed causally from closes of completed minutes
br=collections.defaultdict(lambda:[0,0])
for s,b in bars.items():
    for t,o,h,l,c,v in b:
        p=PREV[s].get(t.date().isoformat())
        if p: x=br[t]; x[0]+=c>p; x[1]+=1
BR={t:a/n for t,(a,n) in br.items() if n>=300}
def day_range(b,i,day):
    hi=lo=None
    for k in range(i-1,-1,-1):
        t=b[k][0]
        if t.date().isoformat()!=day: break
        hi=b[k][2] if hi is None else max(hi,b[k][2]); lo=b[k][3] if lo is None else min(lo,b[k][3])
    return hi,lo
def vwap_at(sym,i): pv,vv=CUM[sym][i]; return pv/vv if vv else None
def trade(day,sym,E,gate,exitp):
    b=bars[sym]; ix=idx[sym]; i=ix.get(E+timedelta(minutes=1))
    if i is None or not PREV[sym].get(day): return None,'NO_PRICE'
    entry=b[i][1]*1.0005; vw=vwap_at(sym,i); A=ATR[sym].get(E)
    if not A or not vw: return None,'NO_IND'
    if gate in('V','Q') and not b[i][1]>vw: return None,'GATE_V'
    if gate=='Q':
        j=ix.get(E-timedelta(minutes=5)); k=ix.get(E-timedelta(minutes=1))
        if j is None or k is None or not b[k][4]>b[j][1]: return None,'GATE_GREEN5'
        hi,lo=day_range(b,i,day)
        if not hi or hi==lo or (b[i][1]-lo)/(hi-lo)<0.60: return None,'GATE_RANGE'
        if b[i][1]-vw>1.5*A: return None,'GATE_EXT'
    stop=entry-1.8*A
    if (entry-stop)/entry>0.02: return None,'STOP_WIDE'
    exit_px=None; reason=None; lastc=entry
    for t,o,h,l,c,v in b[i:]:
        if t.date().isoformat()!=day: break
        if t.strftime('%H:%M')>='15:20': exit_px=o*0.9995; reason='TIME'; break
        if t>b[i][0] and l<=stop: exit_px=min(stop,o)*0.9995; reason='STOP'; break
        lastc=c
        te=t+timedelta(minutes=1)
        if exitp=='TRAIL' and te.minute%5==0:
            m15=te.replace(minute=(te.minute//15)*15); j15=ix.get(m15)
            ref=vwap_at(sym,j15) if (j15 is not None and te.strftime('%H:%M')>='09:30') else vwap_at(sym,ix[t]+0) 
            A2=ATR[sym].get(te)
            if ref and A2: stop=max(stop,ref-1.8*A2)
    if exit_px is None: exit_px=lastc*0.9995; reason='DATA_END'
    g=(exit_px/entry-1)*100
    return dict(day=day,sym=sym,E=E.isoformat(),net=g-0.20,reason=reason,regime=('UP' if BR.get(E,0.5)>=0.6 else 'DOWN' if BR.get(E,0.5)<=0.4 else 'MID')),None
def tmpl_ok(name,f):
    if f&{'RO','EX'}: return False
    o=f&OTHERS
    return {'IB_ANY':'IB' in f,'IB_PLUS':'IB' in f and bool(o),'IB_ONLY':'IB' in f and not o,'OTHER2':'IB' not in f and len(o)>=2}[name]
eras={'OLD':set(days_old),'NEW':set(days_new)}
rnd=random.Random(11)
def summ(tr):
    if not tr: return dict(n=0)
    x=[t['net'] for t in tr]; pos=sum(v for v in x if v>0); neg=-sum(v for v in x if v<0)
    by=collections.defaultdict(list)
    for t in tr: by[t['day']].append(t['net'])
    ds=list(by); m=[]
    for _ in range(3000):
        pk=rnd.choices(ds,k=len(ds)); xs=[v for d in pk for v in by[d]]; m.append(statistics.mean(xs))
    m.sort(); top3=sorted(x)[:-3] if len(x)>3 else []
    return dict(n=len(x),win=round(100*sum(v>0 for v in x)/len(x),1),mean=round(statistics.mean(x),3),median=round(statistics.median(x),3),
                pf=round(pos/neg,3) if neg else None,ci=[round(m[75],3),round(m[2924],3)],mean_ex_top3=round(statistics.mean(top3),3) if top3 else None,days=len(ds))
res={}; trades_all={}
for era,days in eras.items():
    for univ,uset in (('U788',set(bars)),('CORE497',set(bars)&CORE)):
        for tm in ('IB_ANY','IB_PLUS','IB_ONLY','OTHER2'):
            for gate in ('NONE','V','Q'):
                for ex in ('FIXED','TRAIL'):
                    tr=[];rc=collections.Counter()
                    for (day,sym),lst in PREP.items():
                        if day not in days or sym not in uset: continue
                        for E,f in lst:
                            if not tmpl_ok(tm,f): continue
                            t,why=trade(day,sym,E,gate,ex)
                            if why: rc[why]+=1; continue
                            tr.append(t); break
                    k=f"{era}|{univ}|{tm}|{gate}|{ex}"; res[k]=dict(summ(tr),rejects=dict(rc)); trades_all[k]=tr
cand="OLD|U788|IB_PLUS|Q|TRAIL"
reg={}
for k in (cand,"NEW|U788|IB_PLUS|Q|TRAIL","OLD|U788|IB_ANY|Q|TRAIL","NEW|U788|OTHER2|Q|TRAIL"):
    reg[k]={r:summ([t for t in trades_all[k] if t['regime']==r]) for r in ('UP','MID','DOWN')}
json.dump(dict(results=res,regime=reg,sample_trades={cand:trades_all[cand][:40]}),open(OUT,'w'),indent=1,default=str)
for k,v in res.items():
    if '|U788|' in k or k.startswith('OLD|CORE497|IB_PLUS'): print(k,{x:v.get(x) for x in ('n','win','mean','median','pf','ci','mean_ex_top3')})
print(json.dumps(reg,indent=0)[:3000])
