"""Read-only, bounded-memory research audit. Never runs the live engine/report."""
import csv, json, math, re, sqlite3, statistics
from collections import defaultdict, Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import quanttrade_engine as engine

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'research_2026-10-08'
IST = ZoneInfo('Asia/Kolkata')
DAY = '2026-10-08'
START, END = '2026-10-08T03:45:00+00:00', '2026-10-08T10:00:00+00:00'
CUTOFF = '2026-10-08T10:01:00+00:00'
def dt(s): return datetime.fromisoformat(s)
def ist(s): return dt(s).astimezone(IST).isoformat() if s else None
def num(s):
    v = engine.number(s)
    return v if v is not None and math.isfinite(v) else None
def dump(name, obj): (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf8')
def table(name, rows):
    if not rows: return
    with (OUT/name).open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
def bucket_time(s):
    m=re.search(r'(\d+)(?:st|nd|rd|th)\s+Oct,\s*(\d+):(\d+)(am|pm)',s or '',re.I)
    if not m:return None
    day,h,minute,ap=m.groups();h=int(h)%12+(12 if ap.lower()=='pm' else 0)
    return datetime(2026,10,int(day),h,int(minute),tzinfo=IST)
def stats(rows, key='observed_since_call_pct'):
    vals=[r[key] for r in rows if r.get(key) is not None]
    n=len(vals);wins=sum(x>1e-8 for x in vals);loss=sum(x< -1e-8 for x in vals)
    return dict(records=len(rows),priced=n,winners=wins,losers=loss,flat=n-wins-loss,
        winner_pct=round(100*wins/n,2) if n else None,loser_pct=round(100*loss/n,2) if n else None,
        sum_percentage_points=round(sum(vals),4),equal_weight_mean_pct=round(statistics.mean(vals),4) if n else None,
        protection_reached=sum(r.get('profit_protection_reached',False) for r in rows))

def main():
    OUT.mkdir(exist_ok=True)
    db=sqlite3.connect(f'file:{ROOT / "quanttrade_evidence.sqlite3"}?mode=ro',uri=True)
    db.row_factory=sqlite3.Row;db.execute('BEGIN')
    ledger=[dict(r) for r in db.execute('select * from opportunity_ledger where session_date=?',(DAY,))]
    metas=[dict(r) for r in db.execute('select id,source,captured_at_utc,completed_bucket_text from browser_snapshots where captured_at_utc>=? and captured_at_utc<? order by captured_at_utc',('2026-10-07T18:30','2026-10-08T18:30'))]
    bysource=defaultdict(list)
    for r in metas:bysource[r['source']].append(r)
    coverage=[];gaps=[]
    for source,rr in bysource.items():
        market=[r for r in rr if START<=r['captured_at_utc']<=END]
        times=[dt(START)]+[dt(r['captured_at_utc']) for r in market]+[dt(END)]
        for a,b in zip(times,times[1:]):
            if (b-a).total_seconds()>120:gaps.append(dict(source=source,start_ist=ist(a.isoformat()),end_ist=ist(b.isoformat()),seconds=(b-a).total_seconds()))
        coverage.append(dict(source=source,calendar_captures=len(rr),market_captures=len(market),first_ist=ist(rr[0]['captured_at_utc']),last_ist=ist(rr[-1]['captured_at_utc']),market_first_ist=ist(market[0]['captured_at_utc']) if market else None,market_last_ist=ist(market[-1]['captured_at_utc']) if market else None,max_gap_seconds=max((b-a).total_seconds() for a,b in zip(times,times[1:]))))
    table('coverage.csv',coverage);table('capture_gaps_over_120_seconds.csv',gaps)
    # Keep only relevant symbols' compact observation paths; audit all columns streaming.
    wanted={r['symbol'] for r in ledger};paths=defaultdict(list);entry_rows=defaultdict(list)
    calltimes={(r['symbol'],r['entry_ready_utc']) for r in ledger}
    field_total=Counter();missing=Counter();header_sizes=Counter();conflicts=[];duplicates=0;stale=Counter();row_count=0;delivery=Counter();relative_equal=0
    snapshot_symbols={};current=None
    def flush():
        nonlocal duplicates
        for symbol,rr in snapshot_symbols.items():
            vals={num(r['columns'].get('ltp')) for r in rr}; vals.discard(None)
            duplicates+=len(rr)-len({(r['scanner_family'],json.dumps(r['columns'],sort_keys=True)) for r in rr})
            if len(vals)>1:conflicts.append(dict(snapshot_id=rr[0]['snapshot_id'],symbol=symbol,capture_ist=ist(rr[0]['captured_at_utc']),ltps='|'.join(map(str,sorted(vals)))))
            if symbol in wanted and len(vals)==1 and rr[0]['fresh']:
                paths[symbol].append((rr[0]['captured_at_utc'],next(iter(vals))))
            if (symbol,rr[0]['captured_at_utc']) in calltimes:entry_rows[(symbol,rr[0]['captured_at_utc'])]=rr
    for row in db.execute('select snapshot_id,captured_at_utc,completed_bucket_text,scanner_family,symbol,columns_json from dashboard_row_history where captured_at_utc>=? and captured_at_utc<=? order by snapshot_id,id',(START,CUTOFF)):
        r=dict(row)
        if current!=r['snapshot_id']:flush();snapshot_symbols={};current=r['snapshot_id']
        c={k.lower():v for k,v in json.loads(r.pop('columns_json')).items()};r['columns']=c;row_count+=1;header_sizes[len(c)]+=1
        delivery[str(c.get('delivery %'))]+=1
        relative_equal+=num(c.get('stock vs sector %')) is not None and num(c.get('stock vs sector %'))==num(c.get('% change'))
        bt=bucket_time(r['completed_bucket_text']);age=(dt(r['captured_at_utc'])-bt).total_seconds() if bt else None
        r['fresh']=bt is not None and bt.date().isoformat()==DAY and age is not None and 0<=age<=360
        if not r['fresh']:stale[r['snapshot_id']]+=1
        for k,v in c.items():
            field_total[k]+=1
            if not str(v).strip() or str(v).lower() in ('nan','none','null','—','-','n/a'):missing[k]+=1
        snapshot_symbols.setdefault(r['symbol'],[]).append(r)
    flush()
    table('column_availability.csv',[dict(column=k,rows_present=v,blank_or_nan=missing[k],absent_rows=row_count-v) for k,v in sorted(field_total.items())])
    table('conflicting_ltp_observations.csv',conflicts)
    # Raw alert tables: deduplicate by exact family, trigger, symbol; earliest observation retained.
    events={};trigger_sizes={};alert_errors=0
    def ingest(alert,when,count,stocks,observed,origin):
        nonlocal alert_errors
        try:t=datetime.strptime(when,'%a, %b %d, %Y %I:%M %p').replace(tzinfo=IST)
        except (ValueError,TypeError):alert_errors+=1;return
        if t.date().isoformat()!=DAY:return
        family=re.sub(r'^Alert for\s*','',alert).strip()
        symbols=[s.strip().upper() for s in stocks.split(',') if s.strip()]
        key=(family,t.isoformat());n=num(count)
        trigger_sizes[key]=max(trigger_sizes.get(key,(0,0)),(int(n or 0),len(symbols)))
        for s in symbols:
            k=(s,t.isoformat(),family)
            if k not in events:events[k]=(observed,origin)
    for snap in db.execute('select captured_at_utc,tables_json from browser_snapshots where source="chartink_alerts" and captured_at_utc>=? and captured_at_utc<? order by captured_at_utc',('2026-10-07T18:30','2026-10-08T18:30')):
        for tb in json.loads(snap['tables_json']):
            for r in tb.get('rows',[]):
                if len(r)>=4:ingest(*r[:4],snap['captured_at_utc'],'SQLite raw alert table')
    export_dir=Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-08_with updated scanner filter ')
    for p in sorted(export_dir.glob('all_alert_triggers*.csv')):
        for r in csv.DictReader(p.open(encoding='utf-8-sig')):ingest(r.get('Alert Name',''),r.get('Triggered At',''),r.get('Count',''),r.get('Stocks',''),None,p.name)
    first={}
    for (s,t,f),(observed,origin) in sorted(events.items(),key=lambda item:item[0][1]):
        if s not in first:first[s]=(t,f,ist(observed),origin)
    table('alert_truncation.csv',[dict(family=f,trigger_ist=t,reported_count=n,listed_count=l) for (f,t),(n,l) in trigger_sizes.items() if n>l])
    table('first_alerts.csv',[dict(symbol=s,trigger_ist=a[0],family=a[1],first_capture_ist=a[2],source=a[3]) for s,a in sorted(first.items())])
    export_quotes=defaultdict(set)
    for p in sorted(export_dir.glob('*.csv')):
        if 'all_alert' in p.name:continue
        for x in csv.DictReader(p.open(encoding='utf-8-sig')):
            if x.get('Date','').startswith("8th Oct'26 3:29") and num(x.get('Ltp')) is not None:export_quotes[x.get('Symbol')].add(num(x['Ltp']))
    results=[]
    for r in ledger:
        p=json.loads(r['last_payload_json']);s=r['symbol'];side=r['side'];call=r['entry_ready_utc'];e=num(r['entry_ltp']);direction=1 if side=='long' else -1
        market=bool(call and START<=call<=END and e and e>0)
        path=[(t,v) for t,v in paths.get(s,[]) if call and t>=call] if market else []
        returns=[direction*(v/e-1)*100 for t,v in path] if e else []
        rr=entry_rows.get((s,call),[]);family=sorted({x['scanner_family'] for x in rr if x['scanner_family'] in engine.RULES[side]['primary_families']})
        selected=next((x for f in engine.RULES[side]['primary_families'] for x in sorted(rr,key=lambda x:-sum(bool(v) for v in x['columns'].values())) if x['scanner_family']==f),None)
        grade=score=None
        if selected:
            c=selected['columns'];groups=engine.long_groups(c,engine.RULES[side]) if side=='long' else engine.short_groups(c,engine.RULES[side],family)
            grade,score,_,_=engine.rule_grade(dict(row=c,groups=groups,families=family),side)
        trails=json.loads(r['trailing_history_json'] or '[]');market_trails=[x for x in trails if call and call<=x['observed_at_utc']<=CUTOFF]
        firsttrail=trails[0]['trail_stop'] if trails else None
        hit=None
        for t,v in path:
            # Stop must have existed strictly before this observation.
            prior=[x for x in market_trails if x['observed_at_utc']<t]
            if prior:
                stop=prior[-1]['trail_stop']
                if (side=='long' and v<=stop) or (side=='short' and v>=stop):hit=(t,v,stop);break
        one=next(((t,v) for (t,v),ret in zip(path,returns) if ret>=1),None)
        observed=returns[-1] if returns else None
        record=dict(symbol=s,side=side,call_time_ist=ist(call),fixed_call_ltp=e,entry_low=r['entry_range_low'],entry_high=r['entry_range_high'],entry_market_hours=market,
            entry_families_reconstructed=' | '.join(family),entry_grade_reconstructed_current_code=grade,entry_score_reconstructed_current_code=score,
            latest_stored_grade=p.get('grade'),latest_stored_families=' | '.join(p.get('families',[])),first_verified_available_alert_ist=first.get(s,(None,))[0],
            last_market_observation_ist=ist(path[-1][0]) if path else None,last_market_ltp=path[-1][1] if path else None,observations=len(path),
            observed_since_call_pct=round(observed,6) if observed is not None else None,MFE_sampled_pct=round(max([0]+returns),6) if returns else None,MAE_sampled_pct=round(min([0]+returns),6) if returns else None,
            profit_protection_reached=bool(one),first_1pct_ist=ist(one[0]) if one else None,
            initial_stop_history_first=firsttrail,latest_stored_stop=r['trailing_stop'],best_market_trail=(max if side=='long' else min)(x['trail_stop'] for x in market_trails) if market_trails else None,
            prior_stop_cross_ist=ist(hit[0]) if hit else None,observed_cross_ltp=hit[1] if hit else None,
            observed_cross_result_pct=round(direction*(hit[1]/e-1)*100,6) if hit else None,
            protection_before_cross=bool(one and (not hit or one[0]<hit[0])),
            terminal_research='TRAIL STOP HIT (sampled cross)' if hit else ('UNKNOWN' if not path else ('EXIT REVIEW' if 'EXIT' in r['lifecycle_status'] else 'REVERSAL / STALE' if 'REVERSAL' in r['lifecycle_status'] else 'OPEN')),
            stored_terminal_state=r['lifecycle_status'],latest_payload_ltp=num(p.get('ltp')),latest_payload_since_call_pct=round(direction*(num(p.get('ltp'))/e-1)*100,6) if e and num(p.get('ltp')) is not None else None,
            exclusion='OFF-HOURS OR MISSING ENTRY' if not market else 'NO UNAMBIGUOUS FRESH POST-CALL OBSERVATION' if not path else '',
            quality_note='Global bucket only; individual candle completion unverified; grade reconstructed using current code, not frozen at call')
        results.append(record)
        ex=export_quotes.get(s,set());ev=next(iter(ex)) if len(ex)==1 else None
        record['export_1529_ltp']=ev
        record['export_endpoint_since_call_pct']=round(direction*(ev/e-1)*100,6) if market and ev is not None and e else None
        record['export_endpoint_note']='Endpoint only; no afternoon path or executable exit inferred'
        record['result_after_first_1pct_at_last_sample_pct']=observed if one else None
        record['profit_protection_label']='PROFIT-PROTECTION REACHED (sampled full path)' if one else 'NOT OBSERVED / UNKNOWN BETWEEN SAMPLES'
    table('all_calls.csv',results);dump('all_calls.json',results)
    eligible=[r for r in results if not r['exclusion']]
    grouped=defaultdict(list)
    for r in eligible:grouped[(r['side'],r['entry_grade_reconstructed_current_code'],r['entry_families_reconstructed'])].append(r)
    table('family_grade_outcomes.csv',[dict(side=k[0],reconstructed_grade=k[1],families=k[2],**stats(v)) for k,v in grouped.items()])
    summary=dict(snapshot_max_id=max(r['id'] for r in metas),calendar_ledger_records=len(results),market_entry_records=sum(r['entry_market_hours'] for r in results),eligible_records=len(eligible),
        normalized_market_rows=row_count,header_size_distribution=dict(header_sizes),exact_duplicate_rows=duplicates,conflicting_symbol_snapshots=len(conflicts),stale_global_bucket_snapshots=len(stale),
        delivery_value_distribution=dict(delivery),sector_relative_equals_daily_change_rows=relative_equal,
        deduplicated_alert_symbol_events=len(events),unique_alert_triggers=len(trigger_sizes),truncated_alert_triggers=sum(n>l for n,l in trigger_sizes.values()),alert_parse_errors=alert_errors,
        all_stored_endpoint=stats(results,'latest_payload_since_call_pct'),market_observed=stats(eligible),
        sides={side:stats([r for r in eligible if r['side']==side]) for side in ('long','short')},
        export_endpoint_sides={side:stats([r for r in results if r['entry_market_hours'] and r['side']==side],'export_endpoint_since_call_pct') for side in ('long','short')},
        grades={str(g):stats([r for r in eligible if r['entry_grade_reconstructed_current_code']==g]) for g in (1,2,3)},
        sampled_stop_cross=stats([r for r in eligible if r['observed_cross_result_pct'] is not None],'observed_cross_result_pct'))
    # Preserve exact broker data separately, without guessing symbol mappings.
    snap=db.execute('select captured_at_utc,body_text from browser_snapshots where source="axis_portfolio" order by id desc limit 1').fetchone()
    lines=[x.strip() for x in snap['body_text'].splitlines() if x.strip()];pos=lines.index('Scrip Name')+8;portfolio=[]
    while pos+9<len(lines) and re.fullmatch('[A-Z0-9&-]+',lines[pos]):
        v=lines[pos:pos+10];pos+=10;s=v[0];last=paths.get(s,[])
        latest=db.execute('select captured_at_utc,scanner_family from dashboard_row_history where symbol=? and captured_at_utc>=? and captured_at_utc<=? order by captured_at_utc desc limit 1',(s,START,CUTOFF)).fetchone()
        portfolio.append(dict(zip(['symbol','broker_ltp','quantity','average_price','invested_value','current_value','overall_pnl','overall_pct_displayed','today_pnl','today_pct_displayed'],v),capture_ist=ist(snap['captured_at_utc']),exact_dashboard_family=latest['scanner_family'] if latest else 'NO EXACT MATCH',dashboard_capture_ist=ist(latest['captured_at_utc']) if latest else None,first_alert_ist=first.get(s,(None,))[0],action='REVIEW' if latest else 'NO EVIDENCE'))
    table('portfolio.csv',portfolio);dump('portfolio.json',portfolio)
    dump('summary.json',summary)
    db.rollback();db.close()
    print(json.dumps(summary,indent=2))
if __name__=='__main__':main()
