"""Alert-only proxy of the Chartink alert-first confluence (v20.1 family sets). PRE-REGISTERED 2026-10-22 06:15 IST.
Bucket = 5-minute bucket end (alert minute rounded up). LONG: >= 2 distinct credits among bullish_primary in one bucket,
no bearish primary in that bucket. SHORT: >= 2 bearish primary, or 1 bearish primary + TOP LOSER; no >= 2 bullish
primary and no SHORT EXIT (cover-exit veto) in that bucket. Window: bucket end >= start (09:20 P/C, 09:45 T/CT) and
< 14:00. Credit merge (C/CT): BREAKOUT + VOLUME BLAST count once. First qualifying bucket per symbol/side/day only."""
import json,sys,collections
from datetime import datetime,timedelta
BULL=['BREAKOUT DETECTOR','EARLY MOMENTUM DISCOVERY','INSTITUTIONAL BUYING DETECTOR','SWING ACCUMULATION BUILDER','VOLUME BLAST DETECTOR']
BEAR=['RISK-OFF / LONG EXIT STATE','EXHAUSTION + SELLER DOMINANCE DETECTOR']
MERGE=[{'BREAKOUT DETECTOR','VOLUME BLAST DETECTOR'}]
def bucket_end(t):
    m=(t.minute//5)*5; b=t.replace(minute=m,second=0)
    return b if t==b else b+timedelta(minutes=5)
def credits(fams,merge):
    return {next((i for i,g in enumerate(MERGE) if f in g),f) if merge else f for f in fams}
def load(path):
    by=collections.defaultdict(lambda: collections.defaultdict(set))   # (day,sym) -> bucket -> fams
    for t,fam,sym in json.load(open(path)):
        fam=fam.upper()
        t=datetime.fromisoformat(t); be=bucket_end(t)
        by[(t.date().isoformat(),sym)][be].add(fam)
    return by
def entries(by,merge,start):
    out={}
    for (day,sym),buckets in by.items():
        for be in sorted(buckets):
            f=buckets[be]; hm=be.strftime('%H:%M')
            if not(start<=hm<'14:00'): continue
            bull=f&set(BULL); bear=f&set(BEAR)
            if (day,sym,'long') not in out and len(credits(bull,merge))>=2 and not bear:
                out[(day,sym,'long')]=be
            if (day,sym,'short') not in out and (len(bear)>=2 or (bear and 'TOP LOSER DETECTOR' in f)) and len(bull)<2 and 'SHORT EXIT (COVER EXIT)' not in f:
                out[(day,sym,'short')]=be
    return out
CELLS={'P':(False,'09:20'),'C':(True,'09:20'),'T':(False,'09:45'),'CT':(True,'09:45')}
if __name__=='__main__':
    by=load(sys.argv[1]); allk=set()
    for c,(m,s) in CELLS.items():
        e=entries(by,m,s); allk|={(d,sy) for d,sy,_ in e}
        print(c,len(e),collections.Counter(k[2] for k in e))
    print("distinct symbols",len({s for _,s in allk}),"symbol-days",len(allk))
