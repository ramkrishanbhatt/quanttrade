import csv,glob,json,re,sys,collections
from datetime import datetime
X=sys.argv[1]; out=sys.argv[2]
ev=set(); per=collections.Counter(); fams=collections.Counter(); trunc=collections.Counter()
for f in glob.glob(X+"/QuantTrade_2026-*/**/all_alert_triggers*.csv",recursive=True):
    if "__MACOSX" in f: continue
    with open(f,encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            name=re.sub(r"^Alert for\s+","",r["Alert Name"]).strip()
            fam=re.sub(r"^[^A-Z0-9]+","",name).strip()
            t=datetime.strptime(r["Triggered At"].strip(),"%a, %b %d, %Y %I:%M %p")
            syms=[s.strip() for s in r["Stocks"].split(",") if s.strip()]
            cnt=int(r["Count"]) if r["Count"].strip().isdigit() else len(syms)
            if cnt>len(syms): trunc[fam]+=1
            for s in syms: ev.add((t.isoformat(),fam,s))
            fams[fam]+=1; per[t.date().isoformat()]+=1
json.dump(sorted(ev),open(out,"w"))
print("events",len(ev)); print(sorted(per.items())); print(fams.most_common()); print("truncated firings",dict(trunc))
