"""Confluence study over both scanner eras. PRE-REGISTERED 2026-10-22 ~07:05 IST before any outcome of this study was computed.

Eras: OLD = 2026-08-13..2026-09-18 (25 sessions, Aug-21 scanner logic: market cap > 500 cr, price > 20);
      NEW = 2026-09-21..2026-10-21 (21 sessions, Sep-30 logic, no market-cap/price filter).
Universe: 788 liquid NSE EQ (median-5 turnover >= Rs 10 cr, close >= Rs 50, measured 2026-10-21; mild look-ahead, flagged).
Tags (era-normalised): BO breakout, VB volume blast, EM early momentum, IB institutional buying, SA swing accumulation,
TG top-gainer detector, WA weekly bull cross | TL top-loser detector, EX exhaustion (old: TOP EXHAUSTION SHORT + EXHAUSTION/
REJECTION; new: EXHAUSTION + SELLER DOMINANCE), RO risk-off/long exit (old also LONG EXIT (SELL EXIT)), OB overbought (old only),
WB weekly bear cross | CE cover exit.
Signal: 5m bucket end E; confluence = tags fired in that same bucket (engine semantics).
Rule = required tag subset S (size 1-3, side-specific tags) + one context filter from:
  ALL | VWAP (entry on trade side of session VWAP) | CHG0_2 / CHG2_5 (signed day change at entry in [0,2)% / [2,5)%, sign
  flipped for shorts) | T1 09:20-10:00 | T2 10:00-12:00 | T3 12:00-14:00 ; always: no opposite-side primary tag in the bucket.
First qualifying bucket per symbol/side/day. Entry = open of the 1m bar at E (<= 2 min later). Exit = protective stop 1.8 x
ATR14(5m) (stop first; 0.05% slippage) else 15:20 open. Reject if stop > 3.5%. Net = gross - 0.20% (Rs 1 lakh notional).
Selection: DISCOVERY = first 60% of sessions of each era. A rule qualifies if n >= 30 in BOTH eras' discovery sets and
net mean > 0 in BOTH. Rank by min(era discovery means). Top 5 per side go to HOLDOUT (last 40% of each era), reported with
day-block bootstrap 95% CI. Every tested rule is counted (multiple-testing disclosure). A rule is "supported" only if
holdout net mean > 0 in both eras AND pooled holdout CI lower bound > 0.
Top gainer/loser study (descriptive): daily top-10 gainers/losers of the liquid universe by close vs previous close; tag
signatures seen before 11:00 vs base rate (lift), and remaining move after the first signal."""
import json,gzip,sys,collections,itertools,statistics,random
from datetime import datetime,timedelta
W=sys.argv[1]; OUT=sys.argv[2]
TAGMAP={'BREAKOUT DETECTOR':'BO','VOLUME BLAST DETECTOR':'VB','EARLY MOMENTUM DETECTOR':'EM','EARLY MOMENTUM DISCOVERY':'EM',
 'INSTITUTIONAL BUYING DETECTOR':'IB','SWING ACCUMULATION BUILDER':'SA','TOP GAINER DETECTOR':'TG','SCANNER GROUP A — FRESH WEEKLY BULL CROSS':'WA',
 'TOP LOSER DETECTOR':'TL','TOP EXHAUSTION SHORT':'EX','EXHAUSTION / REJECTION DETECTOR':'EX','EXHAUSTION + SELLER DOMINANCE DETECTOR':'EX',
 'RISK-OFF / LONG EXIT STATE':'RO','LONG EXIT (SELL EXIT)':'RO','OVERBOUGHT WATCHLIST FOR SHORT':'OB','SCANNER GROUP B — FRESH WEEKLY BEAR CROSS':'WB',
 'SHORT EXIT (COVER EXIT)':'CE'}
LONG=['BO','VB','EM','IB','SA','TG','WA']; SHORT=['TL','EX','RO','OB','WB']
OPP={'long':{'TL','EX','RO','OB','WB'},'short':{'BO','EM','IB','SA','TG','WA'}}
def bucket_end(t):
    b=t.replace(minute=(t.minute//5)*5,second=0); return b if t==b else b+timedelta(minutes=5)
sig=collections.defaultdict(lambda: collections.defaultdict(set))
unk=collections.Counter()
for f in ('events_old.json','events.json'):
    for t,fam,sym in json.load(open(W+'/'+f)):
        tag=TAGMAP.get(fam.upper()) or TAGMAP.get(fam)
        if not tag: unk[fam]+=1; continue
        t=datetime.fromisoformat(t); sig[(t.date().isoformat(),sym)][bucket_end(t)].add(tag)
bars={}
for p in ('research_1m_2026-08-10_2026-09-20.json.gz','research_1m_2026-09-21_2026-10-21.json.gz'):
    for s,v in json.loads(gzip.decompress(open(sys.argv[3]+'/'+p,'rb').read())).items():
        bars.setdefault(s,[]).extend((datetime.fromisoformat(r[0]).replace(tzinfo=None),r[1],r[2],r[3],r[4],r[5]) for r in v['rows'])
for s in bars:
    d={b[0]:b for b in bars[s]}; bars[s]=[d[k] for k in sorted(d)]
idx={s:{b[0]:i for i,b in enumerate(v)} for s,v in bars.items()}
# per-symbol helpers: session VWAP cumulative, prev close, ATR5 at 5m ends, day close
CUM={};PREV={};DAYCLOSE={};ATR={}
for s,b in bars.items():
    acc=[];pv=vv=0.0;d=None;last=None;prevc={};dc={}
    for t,o,h,l,c,v in b:
        if t.date()!=d:
            if d is not None: dc[d.isoformat()]=last
            prevc[t.date().isoformat()]=last; pv=vv=0.0; d=t.date()
        acc.append((pv,vv)); pv+=(h+l+c)/3*v; vv+=v; last=c
    if d is not None: dc[d.isoformat()]=last
    CUM[s]=acc;PREV[s]=prevc;DAYCLOSE[s]=dc
    agg=collections.OrderedDict()
    for t,o,h,l,c,v in b:
        k=t.replace(minute=(t.minute//5)*5)
        if k not in agg: agg[k]=[o,h,l,c]
        else: a=agg[k];a[1]=max(a[1],h);a[2]=min(a[2],l);a[3]=c
    out={};atr=None;prev=None;n=0;trs=[]
    for k,(o,h,l,c) in agg.items():
        tr=h-l if prev is None else max(h-l,abs(h-prev),abs(l-prev));prev=c;n+=1
        if n<=14: trs.append(tr); atr=sum(trs)/14 if n==14 else None
        else: atr=(atr*13+tr)/14
        out[k+timedelta(minutes=5)]=atr
    ATR[s]=out
days_old=sorted({d for d,_ in sig if d<'2026-09-20'}); days_new=sorted({d for d,_ in sig if d>'2026-09-20'})
def split(ds): k=int(round(len(ds)*0.6)); return set(ds[:k]),set(ds[k:])
DO,HO=split(days_old); DN,HN=split(days_new)
CACHE={}
def outcome(day,sym,side,E):
    key=(day,sym,side,E)
    if key in CACHE: return CACHE[key]
    r=None; b=bars.get(sym)
    if b and PREV[sym].get(day):
        ix=idx[sym]; i=next((ix[E+timedelta(minutes=k)] for k in range(3) if E+timedelta(minutes=k) in ix),None)
        if i is not None and b[i][0].date().isoformat()==day:
            s=1 if side=='long' else -1; entry=b[i][1]; pv,vv=CUM[sym][i]
            A=ATR[sym].get(b[i][0].replace(minute=(b[i][0].minute//5)*5))
            if A and vv:
                stop=entry-s*1.8*A
                if abs(entry-stop)/entry<=0.035:
                    exitp=None; lastc=entry
                    for t,o,h,l,c,v in b[i:]:
                        if t.date().isoformat()!=day: break
                        if t.strftime('%H:%M')>='15:20': exitp=o; break
                        if (l<=stop if s==1 else h>=stop): exitp=(min(stop,o) if s==1 else max(stop,o))*(1-s*0.0005); break
                        lastc=c
                    if exitp is None: exitp=lastc
                    g=s*(exitp/entry-1)*100
                    r=dict(net=g-0.20,gross=g,above_vwap=s*(entry-pv/vv)>0,chg=s*(entry/PREV[sym][day]-1)*100,hm=E.strftime('%H:%M'))
    CACHE[key]=r; return r
CTX={'ALL':lambda o:True,'VWAP':lambda o:o['above_vwap'],'CHG0_2':lambda o:0<=o['chg']<2,'CHG2_5':lambda o:2<=o['chg']<5,
     'T1':lambda o:'09:20'<=o['hm']<'10:00','T2':lambda o:'10:00'<=o['hm']<'12:00','T3':lambda o:'12:00'<=o['hm']<'14:00'}
PREP={}; BYTAG=collections.defaultdict(set)
for key,bk in sig.items():
    if key[1] not in bars: continue
    lst=[(E,frozenset(bk[E])) for E in sorted(bk) if '09:20'<=E.strftime('%H:%M')<'14:00']
    if lst:
        PREP[key]=lst
        for _,f in lst:
            for t in f: BYTAG[t].add(key)
def run_rule(side,S,ctx):
    trades=[]
    keys=set.intersection(*(BYTAG[t] for t in S))
    for key in keys:
        day,sym=key
        for E,f in PREP[key]:
            if not S<=f or f&OPP[side]: continue
            o=outcome(day,sym,side,E)
            if o is None or not CTX[ctx](o): continue
            trades.append((day,o['net'])); break
    return trades
def stats(tr,days):
    x=[n for d,n in tr if d in days]; return (len(x),statistics.mean(x) if x else None)
rules=[]
for side,tags in (('long',LONG),('short',SHORT)):
    for k in (1,2,3):
        for S in itertools.combinations(tags,k):
            for ctx in CTX: rules.append((side,frozenset(S),ctx))
res=[]
for side,S,ctx in rules:
    tr=run_rule(side,S,ctx)
    res.append(dict(side=side,tags='+'.join(sorted(S)),ctx=ctx,trades=tr,disc_old=stats(tr,DO),disc_new=stats(tr,DN),hold_old=stats(tr,HO),hold_new=stats(tr,HN)))
qual=[r for r in res if r['disc_old'][0]>=30 and r['disc_new'][0]>=30 and r['disc_old'][1]>0 and r['disc_new'][1]>0]
rnd=random.Random(7)
def boot_day(tr,days,n=4000):
    by=collections.defaultdict(list)
    for d,v in tr:
        if d in days: by[d].append(v)
    ds=list(by)
    if len(ds)<3: return None
    m=[]
    for _ in range(n):
        pick=rnd.choices(ds,k=len(ds)); xs=[v for d in pick for v in by[d]]; m.append(statistics.mean(xs))
    m.sort(); return [round(m[int(.025*n)],3),round(m[int(.975*n)],3)]
top={}
for side in ('long','short'):
    q=sorted([r for r in qual if r['side']==side],key=lambda r:-min(r['disc_old'][1],r['disc_new'][1]))[:5]
    for r in q:
        r['hold_ci_pooled']=boot_day(r['trades'],HO|HN)
        hp=[n for d,n in r['trades'] if d in HO|HN]
        r['hold_pooled']=(len(hp),statistics.mean(hp) if hp else None)
        r['supported']=bool(r['hold_old'][1] and r['hold_old'][1]>0 and r['hold_new'][1] and r['hold_new'][1]>0 and r['hold_ci_pooled'] and r['hold_ci_pooled'][0]>0)
    top[side]=q
# baseline: all signals of any single primary tag
# top gainer / loser descriptive study
tg=collections.Counter(); tgn=collections.Counter(); base=collections.Counter(); remain=[]
for day in days_old+days_new:
    ch={s:(DAYCLOSE[s].get(day)/PREV[s][day]-1)*100 for s in bars if PREV[s].get(day) and DAYCLOSE[s].get(day)}
    if len(ch)<300: continue
    srt=sorted(ch,key=ch.get); gain=set(srt[-10:]); lose=set(srt[:10])
    for s in ch:
        early=set()
        for E,f in sig.get((day,s),{}).items():
            if E.strftime('%H:%M')<'11:00': early|=f
        for t in early: base[t]+=1
        if s in gain:
            for t in early: tg[('G',t)]+=1
            tgn['G']+=1
        if s in lose:
            for t in early: tg[('L',t)]+=1
            tgn['L']+=1
        tgn['ALL']+=1
lift={}
for (g,t),c in tg.items():
    p=c/tgn[g]; pb=base[t]/tgn['ALL']; lift[f"{g}:{t}"]=dict(share_of_movers=round(p,3),base_rate=round(pb,3),lift=round(p/pb,2) if pb else None)
summary=dict(n_rules_tested=len(res),n_qualified=len(qual),days=dict(disc_old=sorted(DO),hold_old=sorted(HO),disc_new=sorted(DN),hold_new=sorted(HN)),
 unknown_families=dict(unk),top={s:[{k:v for k,v in r.items() if k!='trades'} for r in top[s]] for s in top},
 top_mover_tag_lift=dict(sorted(lift.items(),key=lambda kv:-(kv[1]['lift'] or 0))),
 all_rules=[{k:v for k,v in r.items() if k!='trades'} for r in res])
json.dump(summary,open(OUT,'w'),indent=1,default=str)
print("rules tested",len(res),"qualified",len(qual),"unknown",dict(unk))
for s in top:
    for r in top[s]: print(s,r['tags'],r['ctx'],'disc',r['disc_old'],r['disc_new'],'HOLD',r['hold_old'],r['hold_new'],r['hold_pooled'],r['hold_ci_pooled'],'SUPPORTED' if r['supported'] else '')
for k,v in list(summary['top_mover_tag_lift'].items())[:24]: print(k,v)
