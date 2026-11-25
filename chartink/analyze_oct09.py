"""Read-only EOD audit; compact packet plus targeted source verification."""
import csv,json,sqlite3,statistics
from collections import defaultdict,Counter
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from rule_lab import numeric,prepare
R=Path(__file__).resolve().parent
P=R/'output/astra_eod_2026-10-09'
O=R/'output/eod_review_2026-10-09';O.mkdir(exist_ok=True)
Z=ZoneInfo('Asia/Kolkata')
def read(name):return list(csv.DictReader((P/name).open()))
def write(name,rows):
    with (O/name).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]) if rows else []);w.writeheader();w.writerows(rows)
def ist(t):return datetime.fromisoformat(t).astimezone(Z).strftime('%H:%M:%S')
lab=read('rule_lab_calls.csv');labels=read('top10_outcome_labels.csv');active=read('active_rule_lifecycle_calls.csv')
db=sqlite3.connect(f'file:{R / "quanttrade_evidence.sqlite3"}?mode=ro',uri=True)
db.row_factory=sqlite3.Row
paths=defaultdict(list);features={};first={};conflicts=Counter()
interest={r['symbol'] for r in labels+active}
entry_times={(t['symbol'],t['call_time_ist'][11:19]) for t in lab}
snaps=db.execute("select id,captured_at_utc from browser_snapshots where source='chartink_dashboard' and captured_at_utc>='2026-10-09T03:45:00' and captured_at_utc<'2026-10-09T10:01:00' order by captured_at_utc").fetchall()
for snap in snaps:
    tm=ist(snap['captured_at_utc'])
    rows=prepare(db.execute('select scanner_family,symbol,columns_json from dashboard_row_history where captured_at_utc=? and snapshot_id=?',(snap['captured_at_utc'],snap['id'])))
    for symbol,row in rows.items():
        if row['_quote_conflict']:
            conflicts[symbol]+=1;continue
        p=numeric(row.get('ltp'))
        if p is None or p<=0:continue
        if (symbol,tm) in entry_times:features[(symbol,tm)]=row
        if symbol in interest:
            paths[symbol].append((tm,p))
            first.setdefault(symbol,(tm,p,' + '.join(row['_families'])))
out=[]
for r in labels:
    s=r['symbol'];side='long' if r['label']=='TOP_GAINER_10' else 'short';sign=1 if side=='long' else -1
    matches=sorted([t for t in lab if t['symbol']==s and t['side']==side],key=lambda t:t['call_time_ist'])
    main=sorted([t for t in active if t['symbol']==s and t['side']==side],key=lambda t:t['call_time_ist'])
    t=matches[0] if matches else None; f=first.get(s,('','',''))
    price=numeric(r['price']);entry=numeric(t['entry']) if t else None
    out.append(dict(symbol=s,label=r['label'],eod_price=price,eod_change_pct=r['daily_change_pct'],first_scanner_time_ist=f[0],first_scanner_ltp=f[1],first_scanner_families=f[2],lab_call_time_ist=t['call_time_ist'][11:] if t else '',lab_strategy=t['strategy'] if t else '',lab_entry=entry,call_to_eod_directional_pct=round(sign*(price/entry-1)*100,3) if entry else '',lab_frozen_result_pct=t['closed_result_pct'] if t else '',lab_state=t['state'] if t else '',main_call_time_ist=main[0]['call_time_ist'][11:] if main else '',main_entry=main[0]['entry_ltp'] if main else '',quote_conflict_snapshots=conflicts[s],quality_flag='CORPORATE ACTION SUSPECT; exclude raw daily return from ranking' if s in ['MOLDTECH','MOLDTKPAC'] else ''))
write('top20_detection.csv',out)
# Correct packet excursions: only entry-through-exit, no post-exit or after-hours prices.
corrected=[]
for r in active:
    if r['immutable_research_call']!='True':continue
    s=r['symbol'];start=r['call_time_ist'][11:19];end=r['exit_time_ist'][11:19] if r['exit_time_ist'] else '15:30:59'
    entry=float(r['entry_ltp']);sign=1 if r['side']=='long' else -1
    pts=[(tm,sign*(p/entry-1)*100) for tm,p in paths[s] if start<=tm<=end]
    gains=[0]+[g for _,g in pts]
    corrected.append(dict(r,corrected_mfe_pct=round(max(gains),4),corrected_mae_pct=round(min(gains),4),first_protection_time_ist=next((tm for tm,g in pts if g>=1),''),corrected_protection=max(gains)>=1,quote_conflict_snapshots=conflicts[s],excursion_window_end=end))
write('strict_calls_corrected.csv',corrected)
stats=[];tails=[];slices=[];feature_rows=[]
def metric(name,items):
    c=[float(t['closed_result_pct']) for t in items if t['closed_result_pct']!=''];vals=sorted(c)
    return dict(group=name,calls=len(items),closed=len(c),wins=sum(x>0 for x in c),losses=sum(x<0 for x in c),flat=sum(x==0 for x in c),positive_pct=round(sum(x>0 for x in c)/len(c)*100,2) if c else None,mean=round(statistics.mean(c),4) if c else None,median=round(statistics.median(c),4) if c else None,sum_percentage_points=round(sum(c),4),mean_excluding_best5=round(statistics.mean(vals[:-5]),4) if len(c)>5 else None,unresolved=len(items)-len(c),protected=sum(t['profit_protection_reached']=='True' for t in items))
for name in sorted({t['strategy'] for t in lab}):
    ts=[t for t in lab if t['strategy']==name];stats.append(metric(name,ts))
    closed=sorted([t for t in ts if t['closed_result_pct']!=''],key=lambda t:float(t['closed_result_pct']))
    for kind,part in [('worst',closed[:5]),('best',closed[-5:][::-1])]:
        for t in part:tails.append(dict(rank_group=kind,**t))
    for label,pred in [('before_1400',lambda t:t['call_time_ist'][11:16]<'14:00'),('after_1400',lambda t:t['call_time_ist'][11:16]>='14:00'),('volume_ge_1.5',lambda t:(numeric(features.get((t['symbol'],t['call_time_ist'][11:19]),{}).get('vo 20 sma - v/smar')) or 0)>=1.5),('volume_lt_1.5_or_missing',lambda t:(numeric(features.get((t['symbol'],t['call_time_ist'][11:19]),{}).get('vo 20 sma - v/smar')) or 0)<1.5)]:
        slices.append(metric(name+' | '+label,[t for t in ts if pred(t)]))
for t in lab:
    f=features.get((t['symbol'],t['call_time_ist'][11:19]),{})
    feature_rows.append(dict(strategy=t['strategy'],symbol=t['symbol'],call_time_ist=t['call_time_ist'],feature_found=bool(f),entry_daily_change_pct=f.get('% change',''),entry_volume_ratio=f.get('vo 20 sma - v/smar',''),entry_flow_ratio=f.get('5m buy/sell qty ratio',''),entry_market_cap=f.get('market cap',''),entry_vwap15=f.get('15m vwap',''),closed_result_pct=t['closed_result_pct'],state=t['state']))
write('strategy_statistics.csv',stats);write('closed_tails.csv',tails);write('hypothesis_slices.csv',slices);write('entry_features.csv',feature_rows)
print(json.dumps({'stats':stats,'slices':slices,'strict':corrected,'labels':out,'features_found':sum(r['feature_found'] for r in feature_rows)},indent=2))
