import sys,json,collections,statistics
W=sys.argv[1]; CACHE=sys.argv[2]
sys.argv=[sys.argv[0],W,CACHE,'/dev/null',sys.argv[3]]
src=open(W+'/ib_reproduction.py').read().split("eras={")[0].split('"""',2)[2]
exec(src)
G=set(json.load(open(W+'/gpt500.json'))); gt=json.load(open(W+'/gpt_ibq_trades.json'))
mine=[]
for (day,sym),lst in PREP.items():
    if day not in set(days_old) or sym not in G: continue
    for E,f in lst:
        if not tmpl_ok('IB_PLUS',f): continue
        t,why=trade(day,sym,E,'Q','TRAIL')
        if why: continue
        mine.append(t); break
mk={(t['day'],t['sym']):t for t in mine}; gk={(r['day'],r['symbol']):r for r in gt}
both=set(mk)&set(gk)
print("mine",len(mine),round(statistics.mean(t['net'] for t in mine),3),"gpt",len(gt),"both",len(both),"mine-only",len(set(mk)-set(gk)),"gpt-only",len(set(gk)-set(mk)))
same_entry=sum(1 for k in both if mk[k]['E'][11:16]==(lambda m:f"{int(m)//60:02d}:{int(m)%60:02d}")(gk[k]['signal_minute']))
print("same signal bucket",same_entry,"of",len(both))
d=[(k,round(mk[k]['net'],3),round(float(gk[k]['net_pct']),3),mk[k]['reason'],gk[k]['reason']) for k in sorted(both)]
diff=[x for x in d if abs(x[1]-x[2])>0.05]
print("trades in both with |diff|>0.05:",len(diff)); [print(x) for x in diff[:15]]
print("mean on common trades: mine",round(statistics.mean(x[1] for x in d),3),"gpt",round(statistics.mean(x[2] for x in d),3))
print("gpt-only sample",sorted(set(gk)-set(mk))[:10]); print("mine-only sample",sorted(set(mk)-set(gk))[:10])
