import sys,json,collections,statistics,gzip
W=sys.argv[1]; CACHE=sys.argv[2]; CDIR=sys.argv[2]
sys.argv=[sys.argv[0],W,CACHE,'/dev/null',sys.argv[3]]
exec(open(W+'/ib_reproduction.py').read().split("eras={")[0].split('"""',2)[2])
order=list(json.loads(gzip.decompress(open(CDIR+'/research_1m_2026-08-10_2026-09-20.json.gz','rb').read())))
rank={s:i for i,s in enumerate(order)}
out={}
for era,days in (('OLD',set(days_old)),('NEW',set(days_new))):
    tr=[]
    for (day,sym),lst in PREP.items():
        if day not in days: continue
        for E,f in lst:
            if not tmpl_ok('IB_PLUS',f): continue
            t,why=trade(day,sym,E,'Q','TRAIL')
            if why: continue
            t['rank']=rank.get(sym,999); tr.append(t); break
    for lo,hi in ((0,100),(100,250),(250,500),(500,800),(0,500),(0,800)):
        x=[t['net'] for t in tr if lo<=t['rank']<hi]
        x2=sorted(x)[:-3] if len(x)>3 else []
        out[f"{era} rank {lo}-{hi}"]=(len(x),round(statistics.mean(x),3) if x else None,round(statistics.mean(x2),3) if x2 else None)
for k,v in out.items(): print(k,"n, mean, mean_ex_top3:",v)
json.dump(out,open(W+'/ib_rank_out.json','w'))
