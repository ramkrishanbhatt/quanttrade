"""Read-only, session-specific council extraction. Does not activate rules."""
import csv, json, sqlite3, statistics, html, argparse
from collections import defaultdict, Counter
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from rule_lab import prepare, numeric
R=Path(__file__).resolve().parent
parser=argparse.ArgumentParser()
parser.add_argument('--session-date',default='2026-10-12')
args=parser.parse_args()
D=datetime.strptime(args.session_date,'%Y-%m-%d').date().isoformat()
O=R/('output/council_'+D); O.mkdir(exist_ok=True)
Z=ZoneInfo('Asia/Kolkata')
db=sqlite3.connect(f'file:{R/"quanttrade_evidence.sqlite3"}?mode=ro',uri=True)
db.row_factory=sqlite3.Row
db.execute('BEGIN')
def rows(sql,args=()): return [dict(r) for r in db.execute(sql,args)]
def ist(t): return datetime.fromisoformat(t).astimezone(Z).strftime('%Y-%m-%d %H:%M:%S') if t else ''
def write(name,data):
    if not data: return
    with (O/name).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(data[0]));w.writeheader();w.writerows(data)
def metric(name,items):
    v=[r['result'] for r in items if r.get('result') is not None]
    return dict(group=name,n=len(items),closed=len(v),wins=sum(x>0 for x in v),losses=sum(x<0 for x in v),flat=sum(x==0 for x in v),unresolved=len(items)-len(v),win_pct=round(100*sum(x>0 for x in v)/len(v),2) if v else None,mean_pct=round(statistics.mean(v),4) if v else None,median_pct=round(statistics.median(v),4) if v else None,sum_percentage_points=round(sum(v),4),protected=sum(bool(r.get('protected')) for r in items))
snaps=rows("select id,captured_at_utc,completed_bucket_text from browser_snapshots where source='chartink_dashboard' and captured_at_utc>=? and captured_at_utc<? order by captured_at_utc",(D+'T03:45:00',D+'T10:00:00'))
if not snaps: raise SystemExit('No market-hour snapshots for '+D)
paths=defaultdict(list); first={}; conflicts=Counter(); endpoint={}; missing=Counter(); total=0
column_keys=set();column_valid=Counter()
entry_features={}
call_keys={(r['observed_at'],r['symbol']) for r in rows('select observed_at,symbol from research_call_events where session_date=?',(D,))}
for snap in snaps:
    t=snap['captured_at_utc']
    prepared=prepare(db.execute('select scanner_family,symbol,columns_json from dashboard_row_history where captured_at_utc=? and snapshot_id=?',(t,snap['id'])))
    endpoint=prepared
    for s,r in prepared.items():
        if (t,s) in call_keys: entry_features[(t,s)]=r
        total+=1
        for k,v in r.items():
            if k.startswith('_'):continue
            column_keys.add(k)
            if v is not None and str(v).strip() not in ('','None','null','N/A','--','-'):column_valid[k]+=1
        for k in ['ltp','15m vwap','5m buy/sell qty ratio','5m buy qty','5m sell qty','market cap','as roce','as debt/equity','vo 20 sma - v/smar']:
            if numeric(r.get(k)) is None: missing[k]+=1
        if r['_quote_conflict']: conflicts[s]+=1;continue
        p=numeric(r.get('ltp'))
        if p is None or p<=0: continue
        paths[s].append((t,p));first.setdefault(s,(t,p,' | '.join(r['_families'])))
times=[datetime.fromisoformat(s['captured_at_utc']) for s in snaps]
gaps=[dict(start_ist=ist(a.isoformat()),end_ist=ist(b.isoformat()),minutes=round((b-a).total_seconds()/60,2)) for a,b in zip(times,times[1:]) if (b-a).total_seconds()>180]
events=rows('select * from research_call_events where session_date=?',(D,))
ledger={(r['side'],r['symbol']):r for r in rows('select * from opportunity_ledger where session_date=?',(D,))}
exits={(r['side'],r['symbol']):r for r in rows('select * from research_exit_events where session_date=?',(D,))}
calls=[]
for e in events:
    p=json.loads(e['payload_json']);s=e['symbol'];side=e['side'];sign=1 if side=='long' else -1
    l=ledger.get((side,s),{});x=exits.get((side,s));entry=numeric(l.get('entry_ltp'));start=e['observed_at'];end=x['observed_at'] if x else D+'T10:00:00+00:00'
    pts=[(t,v) for t,v in paths[s] if start<=t<=end]
    gains=[(t,sign*(v/entry-1)*100) for t,v in pts] if entry else []
    mfe=max([0]+[v for _,v in gains]);mae=min([0]+[v for _,v in gains]);prot=next((t for t,v in gains if v>=1),None)
    validexit=bool(x and start<=x['observed_at']<D+'T10:00:00+00:00')
    result=round(sign*(x['ltp']/entry-1)*100,4) if validexit and entry else None
    last=paths[s][-1] if paths[s] else ('',None)
    calls.append(dict(symbol=s,side=side,version=e['rules_version'],grade=p.get('grade'),families=' | '.join(p.get('families',[])),call_ist=ist(start),entry=entry,range_low=l.get('entry_range_low'),range_high=l.get('entry_range_high'),last_ltp=last[1],last_quote_ist=ist(last[0]),exit_ist=ist(x['observed_at']) if x else '',exit_ltp=x['ltp'] if x else None,result=result,mfe=round(mfe,4),mae=round(mae,4),protected=bool(prot),first_1pct_ist=ist(prot),state=l.get('lifecycle_status'),trail=l.get('trailing_stop'),trail_history=l.get('trailing_history_json'),quote_conflicts=conflicts[s],observations=len(pts),last_mark_return=round(sign*(last[1]/entry-1)*100,4) if last[1] and entry else None))
    history=json.loads(l.get('trailing_history_json') or '[]')
    stops=[numeric(h.get('trail_stop')) for h in history if start<=h.get('observed_at_utc','')<=end and numeric(h.get('trail_stop')) is not None]
    after=[v for t,v in gains if prot and t>=prot]
    calls[-1].update(tightest_recorded_stop=(max(stops) if side=='long' else min(stops)) if stops else None,
        protection_label='PROFIT-PROTECTION REACHED' if prot else 'NOT OBSERVED',
        after_first_1pct_terminal_return=result if prot and validexit else None,
        after_first_1pct_last_observed_return=after[-1] if after else None,
        after_first_1pct_worst_observed_return=min(after) if after else None,
        quote_age_seconds_at_cutoff=(times[-1]-datetime.fromisoformat(last[0])).total_seconds() if last[0] else None,
        interval_order_and_execution='UNKNOWN_BETWEEN_SNAPSHOTS')
write('immutable_calls.csv',calls)
flow_rows=[]
for e in events:
    f=entry_features.get((e['observed_at'],e['symbol']),{})
    buy=numeric(f.get('5m buy qty'));sell=numeric(f.get('5m sell qty'));ratio=numeric(f.get('5m buy/sell qty ratio'))
    computed=buy/sell if buy is not None and sell and sell>0 else None
    flow_rows.append(dict(symbol=e['symbol'],side=e['side'],call_ist=ist(e['observed_at']),buy_qty=buy,sell_qty=sell,reported_ratio=ratio,computed_ratio=round(computed,6) if computed is not None else None,absolute_difference=round(abs(ratio-computed),6) if ratio is not None and computed is not None else None,ratio_precision_verified=False,daily_average_buy_trade_size=numeric(f.get('daily buy avg qty')),daily_average_sell_trade_size=numeric(f.get('daily sell avg qty')),position_size='UNKNOWN:user risk budget/exposure/product/fill inputs required',quote_conflict=f.get('_quote_conflict'),entry_features_available=bool(f)))
write('call_flow_and_quantity.csv',flow_rows)
stats=[metric('ALL MAIN — signal exits only',calls)]
for side in ['long','short']:stats.append(metric('MAIN '+side,[c for c in calls if c['side']==side]))
for v in sorted({c['version'] for c in calls}):stats.append(metric('VERSION '+v,[c for c in calls if c['version']==v]))
for grade in sorted({str(c['grade']) for c in calls}):stats.append(metric('GRADE '+grade,[c for c in calls if str(c['grade'])==grade]))
timegroups=defaultdict(list)
for c in calls:
    hour=c['call_ist'][11:13]
    timegroups[(c['version'],c['side'],hour+':00–'+str(int(hour)+1).zfill(2)+':00')].append(c)
time_stats=[metric(' / '.join(k),v) for k,v in sorted(timegroups.items())]
write('time_bucket_statistics.csv',time_stats)
grouped=defaultdict(list)
for c in calls:grouped[(c['version'],c['side'],str(c['grade']),c['families'])].append(c)
combos=[metric(' / '.join(k),v) for k,v in grouped.items()]
write('main_statistics.csv',stats);write('exact_confluence.csv',combos)
cfg={r['hash']:json.loads(r['config_json']) for r in rows('select * from lab_config')}
labs=[];ls=[]
for r in rows('select * from lab_trials'):
    p=json.loads(r['payload']); labs.append(dict(session=r['session'],hash=r['hash'],name=cfg.get(r['hash'],{}).get('name',r['hash']),symbol=r['symbol'],side=p.get('side'),call_ist=ist(p.get('call_time')),entry=p.get('entry'),result=p.get('result_pct'),protected=p.get('profit_protection_reached'),stale=p.get('stale'),state=p.get('state'),mfe=p.get('mfe'),mae=p.get('mae')))
for session,key in sorted({(r['session'],r['hash']) for r in labs}):
    group=[r for r in labs if r['session']==session and r['hash']==key]
    ls.append(dict(session=session,hash=key,**metric(group[0]['name'],group),stale=sum(bool(r['stale']) for r in group)))
write('lab_session_statistics.csv',ls);write('lab_calls_today.csv',[r for r in labs if r['session']==D])
labels=[]
for direction,word,reverse in [('long','TOP GAINER',True),('short','TOP LOSER',False)]:
    eligible=[(s,r) for s,r in endpoint.items() if any(word in f.upper() for f in r['_families']) and numeric(r.get('% change')) is not None]
    for s,r in sorted(eligible,key=lambda sr:numeric(sr[1]['% change']),reverse=reverse)[:10]:
        cs=[c for c in calls if c['symbol']==s and c['side']==direction];c=cs[0] if cs else None;f=first.get(s,('',None,''));price=numeric(r.get('ltp'))
        labels.append(dict(label=word,symbol=s,snapshot_ist=ist(snaps[-1]['captured_at_utc']),daily_change_pct=numeric(r.get('% change')),ltp=price,quote_conflict=r['_quote_conflict'],first_seen_ist=ist(f[0]),first_ltp=f[1],first_families=f[2],main_call_ist=c['call_ist'] if c else '',main_entry=c['entry'] if c else None,main_frozen_result=c['result'] if c else None,call_to_endpoint_pct=round((1 if direction=='long' else -1)*(price/c['entry']-1)*100,4) if c and price and c['entry'] and not r['_quote_conflict'] else None))
write('captured_top20.csv',labels);write('capture_gaps.csv',gaps);write('missing_fields.csv',[dict(field=k,missing_rows=v,total_symbol_snapshots=total) for k,v in missing.items()])
write('all_column_presence.csv',[dict(field=k,present_nonempty_rows=column_valid[k],missing_or_empty_rows=total-column_valid[k],total_symbol_snapshots=total,semantics_and_point_in_time_validity='NOT_CERTIFIED_BY_PRESENCE') for k in sorted(column_keys)])
write('first_observations.csv',[dict(symbol=s,first_seen_ist=ist(v[0]),first_ltp=v[1],first_families=v[2]) for s,v in sorted(first.items())])
audit=dict(session=D,snapshots=len(snaps),first_ist=ist(snaps[0]['captured_at_utc']),last_ist=ist(snaps[-1]['captured_at_utc']),last_bucket=snaps[-1]['completed_bucket_text'],median_spacing_seconds=statistics.median((b-a).total_seconds() for a,b in zip(times,times[1:])),gaps=gaps,quote_conflict_symbol_snapshots=sum(conflicts.values()),main=stats,lab=ls,labels=labels)
(O/'summary.json').write_text(json.dumps(audit,indent=2))
def table(data):
    if not data:return '<p>No evidence.</p>'
    return '<table><tr>'+''.join('<th>'+html.escape(k)+'</th>' for k in data[0])+'</tr>'+''.join('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in r.values())+'</tr>' for r in data)+'</table>'
report='<meta charset="utf-8"><title>QuantTrade council evidence '+D+'</title><style>body{font:14px system-ui;margin:28px}table{border-collapse:collapse;font-size:12px}td,th{border:1px solid #bbb;padding:6px}h2{margin-top:36px}</style><h1>QuantTrade — '+D+'</h1><p>As-of '+audit['last_ist']+' IST. Read-only SQLite audit. Gross observed signal returns, NOT executions or portfolio returns. Snapshot excursions are lower bounds; missing intervals can hide stop crossings. Unresolved positions are excluded from closed rates. Last-session scanner samples are not official NSE rankings. Forming candles and per-widget completion remain unverified. This report uses database evidence; supplementary exports are audited separately.</p>'
for title,data in [('Main signal statistics',stats),('Coverage gaps over 3 minutes',gaps),('Rule Lab — sessions kept separate',ls),('Exact immutable entry confluence',combos),('Call-time buckets — descriptive, not optimized',time_stats),('All short calls',[c for c in calls if c['side']=='short']),('Call-time executed flow and quantity meaning',flow_rows),('Captured top gainers and losers',labels),('Every immutable main call',calls)]:report+='<h2>'+title+'</h2>'+table(data)
(O/('EOD_COUNCIL_'+D+'.html')).write_text(report)
db.rollback();db.close()
print(json.dumps(audit,indent=2))
