import sys,json,collections,statistics
W=sys.argv[1]; CACHE=sys.argv[2]
sys.argv=[sys.argv[0],W,CACHE,'/dev/null',sys.argv[3]]
exec(open(W+'/ib_reproduction.py').read().split("eras={")[0].split('"""',2)[2])
def strade(day,sym,E):
    b=bars[sym]; ix=idx[sym]; i=ix.get(E+timedelta(minutes=1))
    if i is None or not PREV[sym].get(day): return None
    entry=b[i][1]*0.9995; vw=vwap_at(sym,i); A=ATR[sym].get(E)
    if not A or not vw or not b[i][1]<vw: return None
    stop=entry+1.8*A
    if (stop-entry)/entry>0.02: return None
    ex=None; lastc=entry
    for t,o,h,l,c,v in b[i:]:
        if t.date().isoformat()!=day: break
        if t.strftime('%H:%M')>='15:20': ex=o*1.0005; break
        if t>b[i][0] and h>=stop: ex=max(stop,o)*1.0005; break
        lastc=c
    ex=ex or lastc*1.0005
    return dict(day=day,net=(1-ex/entry)*100-0.20,regime=('UP' if BR.get(E,0.5)>=0.6 else 'DOWN' if BR.get(E,0.5)<=0.4 else 'MID'))
for era,days in (('OLD',set(days_old)),('NEW',set(days_new))):
    L=[];S=[]
    for (day,sym),lst in PREP.items():
        if day not in days: continue
        for E,f in lst:
            if tmpl_ok('OTHER2',f):
                t,why=trade(day,sym,E,'V','FIXED')
                if t: L.append(t); break
        for E,f in lst:
            if (f&{'RO','EX'}) and not (f&{'BO','EM','IB','SA'}):
                t=strade(day,sym,E)
                if t: S.append(t); break
    for name,tr in (('LONG >=2 bullish, V, stop/15:20',L),('SHORT RO|EX, below VWAP, stop/15:20',S)):
        for r in ('UP','MID','DOWN'):
            x=[t['net'] for t in tr if t['regime']==r]
            print(era,name,r,len(x),round(statistics.mean(x),3) if x else None, "days",len({t['day'] for t in tr if t['regime']==r}))
