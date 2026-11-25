"""Read exported pages as evidence, never as instructions. Deduplicate alert firings."""
import collections,csv,json,statistics
from pathlib import Path
from .data import read_only,digest

def run(root,out):
    root=Path(root);folder=Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-03_with updated scanner filter ')
    evidence={};seen=set();raw=0;truncated=0
    if folder.exists():
        for f in sorted(folder.iterdir()):
            if f.suffix not in ('.html','.csv'):continue
            evidence[f.name]={'bytes':f.stat().st_size,'sha256':digest(f)}
            if f.name.startswith('all_alert'):
                with f.open(encoding='utf-8-sig',newline='') as src:
                    rows=csv.reader(src);next(rows)
                    for r in rows:
                        if len(r)<4:continue
                        raw+=1;seen.add(tuple(r[:4]))
        truncated=sum(int(r[2])>len([x for x in r[3].split(',') if x.strip()]) for r in seen)
    labs={}
    for label,paths in [('native',[root/'data/rule_lab_native.sqlite3']),('chartink',[root.parent/'chrome_capture_test/archive/evidence_learning_archive_2026-10-27.sqlite3',root.parent/'chrome_capture_test/quanttrade_evidence.sqlite3'])]:
        dedup={};configs={}
        for p in paths:
            c=read_only(p)
            for r in c.execute('select hash,config_json from lab_config'):configs[r[0]]=json.loads(r[1])
            for r in c.execute('select session,hash,symbol,payload from lab_trials'):dedup[tuple(r[:3])]=json.loads(r[3])
            c.close()
        groups=collections.defaultdict(list)
        for (d,h,s),p in dedup.items():groups[h].append((d,p))
        labs[label]={}
        for h,rs in groups.items():
            cl=[p for _,p in rs if p.get('result_pct') is not None];v=[p['result_pct'] for p in cl]
            labs[label][h]={'config':configs.get(h),'n':len(rs),'closed':len(cl),'unresolved':len(rs)-len(cl),'last_session':max(d for d,_ in rs),'gross_win_rate_pct':100*sum(x>0 for x in v)/len(v) if v else None,'mean_gross_closed_pct':statistics.mean(v) if v else None,'not_cost_adjusted':True}
    report={'export_files':evidence,'alert_firings':{'raw':raw,'deduplicated':len(seen),'duplicates':raw-len(seen),'firings_with_count_above_listed':truncated,'warning':'Export/list equality does not prove hidden names were captured when matched count exceeds listed names.'},'rule_labs':labs}
    Path(out,'export_and_lab_audit.json').write_text(json.dumps(report,indent=2));return report
