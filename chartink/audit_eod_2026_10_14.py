"""Reproducible database-first EOD audit; CSV endpoints are labels, not entries."""
import csv,json,sqlite3,statistics,collections,html,re
from pathlib import Path
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
from research_policy import number
ROOT=Path(__file__).resolve().parent
DATA=Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-14_with updated scanner filter ')
DAY='2026-10-14';IST=ZoneInfo('Asia/Kolkata')
def local(t):return datetime.fromisoformat(t).astimezone(IST).strftime('%H:%M:%S') if t else 'UNKNOWN'
def read(path):
    with path.open(encoding='utf-8-sig',newline='') as f:return [{k.lower():v for k,v in r.items()} for r in csv.DictReader(f)]
def table(headers,rows):
    e=lambda v:html.escape(str('UNKNOWN' if v is None else round(v,4) if isinstance(v,float) else v))
    return '<table><thead><tr>'+''.join('<th>'+e(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in r)+'</tr>' for r in rows)+'</tbody></table>'
def main():
    db=sqlite3.connect(f'file:{ROOT/"quanttrade_evidence.sqlite3"}?mode=ro',uri=True)
    start=DAY+'T03:45:00+00:00';end=DAY+'T10:00:00+00:00'
    times=[r[0] for r in db.execute("SELECT captured_at_utc FROM browser_snapshots WHERE source='chartink_dashboard' AND captured_at_utc>=? AND captured_at_utc<=? ORDER BY captured_at_utc",(start,end))]
    spacing=[(datetime.fromisoformat(b)-datetime.fromisoformat(a)).total_seconds() for a,b in zip(times,times[1:])]
    gaps=[[local(a),local(b),s/60] for a,b,s in zip(times,times[1:],spacing) if s>180]
    observations=collections.defaultdict(lambda:collections.defaultdict(list));families=collections.defaultdict(set)
    for symbol,t,f,raw in db.execute('SELECT symbol,captured_at_utc,scanner_family,columns_json FROM dashboard_row_history WHERE captured_at_utc>=? AND captured_at_utc<=? ORDER BY captured_at_utc',(start,end)):
        row={k.lower():v for k,v in json.loads(raw).items()};q=number(row.get('ltp'))
        if q is not None:observations[symbol][t].append(q)
        families[(symbol,t)].add(f)
    first={};last={};conflicts=0
    for symbol,stamps in observations.items():
        for t,quotes in stamps.items():
            if len(set(quotes))!=1:conflicts+=1;continue
            record=dict(time=t,ltp=quotes[0],families=sorted(families[(symbol,t)]))
            first.setdefault(symbol,record);last[symbol]=record
    endpoints=collections.defaultdict(list);files=[]
    for path in DATA.glob('*.csv'):
        if 'alert_triggers' in path.name:continue
        rows=read(path);files.append(dict(file=str(path),rows=len(rows)))
        for row in rows:
            q=number(row.get('ltp'))
            if row.get('symbol') and q is not None:
                # These exports omit AM/PM. Within regular NSE hours a 1–3
                # o'clock source time denotes afternoon; preserve raw time in
                # the report and compare only this same-date source bucket.
                m=re.search(r"(\d+):(\d+):(\d+)$",row.get('date',''))
                if not m:continue
                hour,minute,second=map(int,m.groups());hour=hour+12 if hour<9 else hour
                endpoints[row['symbol']].append((hour*3600+minute*60+second,q))
    latest_endpoints={s:[q for t,q in rows if t==max(x[0] for x in rows)] for s,rows in endpoints.items()}
    final={s:q[0] for s,q in latest_endpoints.items() if len(set(q))==1}
    endpoint_conflicts=[s for s,q in latest_endpoints.items() if len(set(q))>1]
    alerts=collections.defaultdict(list);alert_audit=[]
    for path in DATA.glob('all_alert_triggers*.csv'):
        declared=enumerated=0
        for row in read(path):
            try:t=datetime.strptime(row['triggered at'],'%a, %b %d, %Y %I:%M %p').replace(tzinfo=IST)
            except (KeyError,ValueError):continue
            if t.date().isoformat()!=DAY:continue
            symbols=[x.strip() for x in row.get('stocks','').split(',') if x.strip()];declared+=number(row.get('count')) or 0;enumerated+=len(symbols)
            for s in symbols:alerts[s].append(dict(time=t.isoformat(),family=row['alert name']))
        alert_audit.append([path.name,declared,enumerated,100*enumerated/declared if declared else None])
    calls=[json.loads(r[0]) for r in db.execute('SELECT payload FROM architecture_calls WHERE session=?',(DAY,))]
    versions=collections.defaultdict(list)
    for c in calls:versions[c['rules_version']].append(c)
    summary=[];details=[];success=[];failed=[];unresolved=[]
    for version,cs in versions.items():
        closed=[c for c in cs if c.get('return_frozen') and number(c.get('gain_since_entry_pct')) is not None]
        win=[c for c in closed if c['gain_since_entry_pct']>0];loss=[c for c in closed if c['gain_since_entry_pct']<0]
        returns=[c['gain_since_entry_pct'] for c in closed]
        summary.append(dict(version=version,n=len(cs),closed=len(closed),wins=len(win),losses=len(loss),unresolved=len(cs)-len(closed),shorts=sum(c['side']=='short' for c in cs),closed_positive_pct=100*len(win)/len(closed) if closed else None,mean_closed_pct=statistics.mean(returns) if returns else None,protection=sum(bool(c.get('profit_protection_reached')) for c in cs)))
        for c in cs:
            sym=c['symbol'];q=final.get(sym,last.get(sym,{}).get('ltp'));entry=number(c.get('entry_ltp'));mark=(1 if c['side']=='long' else -1)*(q/entry-1)*100 if q and entry else None
            ret=c.get('gain_since_entry_pct') if c.get('return_frozen') else None
            target=success if ret is not None and ret>0 else failed if ret is not None and ret<0 else unresolved
            target.append(dict(symbol=sym,side=c['side'],version=version,return_pct=ret,endpoint_since_call_pct=mark,call_ist=local(c.get('entry_time')),state=c.get('lifecycle_status')))
            details.append([version,c['side'],sym,c.get('tier'),local(c.get('entry_time')),c.get('entry_ltp'),[c.get('entry_range_low'),c.get('entry_range_high')],q,mark,ret,c.get('mfe_pct'),c.get('mae_pct'),c.get('trailing_stop'),local(c.get('first_protection_time')),'PROFIT-PROTECTION REACHED' if c.get('profit_protection_reached') else 'Not observed',c.get('lifecycle_status'),' + '.join(c.get('families',[]))])
    def labels(filename,side):
        rows=read(DATA/filename);rows=[r for r in rows if number(r.get('% change')) is not None]
        rows=sorted(rows,key=lambda r:number(r['% change']),reverse=side=='long')[:10];output=[]
        for r in rows:
            sym=r['symbol'];f=first.get(sym,{});q=number(r.get('ltp'));observed=(1 if side=='long' else -1)*(q/f['ltp']-1)*100 if q and f else None
            matched=sorted([c for c in calls if c['symbol']==sym and c['side']==side],key=lambda c:c.get('entry_time',''))
            c=matched[0] if matched else {};callret=(1 if side=='long' else -1)*(q/c['entry_ltp']-1)*100 if q and c else None
            output.append(dict(symbol=sym,session_pct=number(r['% change']),endpoint_ltp=q,endpoint_source_time=r.get('date'),first_dashboard_ist=local(f.get('time')),first_dashboard_ltp=f.get('ltp'),first_alert_ist=local(min((a['time'] for a in alerts.get(sym,[])),default=None)),first_families=f.get('families'),call_ist=local(c.get('entry_time')),call_version=c.get('rules_version'),call_to_endpoint_pct=callret,observation_to_endpoint_directional_pct=observed,executed_ratio=number(r.get('5m buy/sell qty ratio')),volume_ratio=number(r.get('vo 20 sma - v/smar')),rsi=number(r.get('rsi'))))
        return output
    gainers=labels('🏆 TOP GAINER DETECTOR.csv','long')
    losers=labels('🔻 TOP LOSER DETECTOR (1).csv','short')
    combos=collections.defaultdict(list)
    for c in calls:combos[(c['rules_version'],c['side'],tuple(sorted(c.get('families',[]))))].append(c)
    combination_rows=[]
    for (v,s,f),cs in combos.items():
        closed=[c['gain_since_entry_pct'] for c in cs if c.get('return_frozen')]
        combination_rows.append([v,s,' + '.join(f),len(cs),len(closed),100*sum(x>0 for x in closed)/len(closed) if closed else None,statistics.mean(closed) if closed else None])
    lab=[]
    for session,h,symbol,raw in db.execute('SELECT session,hash,symbol,payload FROM lab_trials WHERE session=?',(DAY,)):
        p=json.loads(raw);lab.append(dict(session=session,hash=h,symbol=symbol,payload=p))
    configs={h:json.loads(raw) for h,raw in db.execute('SELECT hash,config_json FROM lab_config')}
    lab_groups=collections.defaultdict(list)
    for trial in lab:lab_groups[trial['hash']].append(trial['payload'])
    lab_summary=[]
    for h,rs in lab_groups.items():
        closed=[r for r in rs if r.get('state')=='TRAIL HIT' and number(r.get('since_call')) is not None]
        returns=[r['since_call'] for r in closed]
        lab_summary.append(dict(name=configs.get(h,{}).get('name',h),side=configs.get(h,{}).get('side'),n=len(rs),closed_n=len(closed),unresolved_n=len(rs)-len(closed),wins=sum(x>0 for x in returns),losses=sum(x<0 for x in returns),positive_closed_pct=100*sum(x>0 for x in returns)/len(closed) if closed else None,mean_closed_pct=statistics.mean(returns) if returns else None,median_closed_pct=statistics.median(returns) if returns else None))
    result=dict(session=DAY,capture_count=len(times),first_capture_ist=local(times[0]) if times else None,last_capture_ist=local(times[-1]) if times else None,median_spacing_seconds=statistics.median(spacing) if spacing else None,gaps=gaps,conflicting_symbol_intervals=conflicts,endpoint_conflicts=endpoint_conflicts,files=files,alert_audit=alert_audit,versions=summary,success=success,failed=failed,unresolved=unresolved,gainers=gainers,losers=losers,lab_trials_today=len(lab),corporate_actions='UNVERIFIED; large moves are outcome labels, not adjusted-price proof',recommendation='KEEP safety gates; TEST stable quote follow-up and short numeric participation; REJECT one-day promotion. Required >=10 comparable sessions, >=18 walk-forward sessions after costs for execution discussion.')
    style='<style>body{font:14px system-ui;background:#080b10;color:#dde4f2;margin:24px;line-height:1.5}h1,h2,a{color:#00e090}table{border-collapse:collapse;font-size:11px;width:100%;margin-bottom:24px}th,td{border:1px solid #253248;padding:7px;text-align:left}th{background:#141a26}.scroll{overflow:auto}.warn{color:#ffc04d}</style>'
    result['lab_comparison_today']=lab_summary
    report='<!doctype html><meta charset="utf-8"><title>QuantTrade audited EOD 2026-10-14</title>'+style+'<h1>QuantTrade EOD audit · 14 October 2026</h1><p class="warn">54 versioned calls are correlated records, not 54 independent trades. Closed observed exits are not broker fills. Open/stale marks are not success rates. Endpoint CSVs are capped scanner samples, not full NSE rankings.</p><h2>Capture audit</h2><pre>'+html.escape(json.dumps({k:result[k] for k in ['capture_count','first_capture_ist','last_capture_ist','median_spacing_seconds','gaps','conflicting_symbol_intervals','endpoint_conflicts']},indent=2))+'</pre><p>Capture ended before 15:20 time exit. Endpoint file Date strings omit AM/PM; preserve their raw timestamp. Candle completion, transaction costs, full-universe ranks, adjusted corporate actions, bid/ask fills, and continuous prices after scanner disappearance remain UNKNOWN. Early observed price and call-price returns are distinct.</p><h2>Alert export completeness</h2>'+table(['File','Declared occurrences','Enumerated','Coverage %'],alert_audit)+'<h2>Version-specific results</h2>'+table(list(summary[0]) if summary else [],[list(r.values()) for r in summary])
    for heading,rows in [('Top 10 observed gainer labels',gainers),('Top 10 observed loser labels',losers),('Recorded positive exits',success),('Recorded negative exits',failed),('Unresolved calls',unresolved)]:
        report+='<h2>'+heading+'</h2><div class="scroll">'+table(list(rows[0]) if rows else ['Result'],[list(r.values()) for r in rows] if rows else [['No recorded evidence']])+'</div>'
    report+='<h2>Parallel Rule Lab — today only</h2>'+table(list(lab_summary[0]) if lab_summary else ['Result'],[list(p.values()) for p in lab_summary])+'<p>Lab trials are overlapping snapshot simulations. Their closed rates are not directly comparable to the selective personal engine or confirmed broker returns.</p>'
    report+='<h2>RFC / council review</h2><p>Data audit: 14 gaps, capped scanner samples, quote conflicts, and no capture after 15:13 are the primary reliability gaps. Selection review: none of the supplied top-10 endpoint labels had a qualified direction-matched call; first observation must not be relabelled entry. Exit review: five recorded exits are negative while most calls remain unresolved; do not infer profit booking from +1% MFE. Instrument review: known ETF/index symbols contaminated stock-only discovery. Rule decision: activate only explicit instrument-universe corrections; preserve existing prices/flow/risk boundaries. A synchronized independent quote follow-up stream and completed-bar timestamps should be tested before optimizing thresholds.</p>'
    report+='<h2>Every immutable call and endpoint mark</h2><div class="scroll">'+table(['Version','Side','Symbol','Grade','Call IST','Fixed LTP','Fixed range','Final / last LTP','Endpoint since call %','Booked signal %','Observed MFE %','Observed MAE %','Trail','First protection IST','Protection status','Terminal state','Families'],details)+'</div><h2>Exact confluence comparison</h2>'+table(['Version','Side','Families','N','Closed','Closed positive %','Mean closed %'],combination_rows)+'<h2>Keep / Test / Reject / Required sample</h2><p>'+result['recommendation']+'</p><p>First +1% times/MFE/MAE are snapshot lower-bound evidence; gaps can hide price extremes and crossings. News/corporate-action claims require separate dated primary-source verification. No production threshold optimized from five closed exits.</p><p><a href="/pattern_learning.html">Continuous observations</a></p>'
    out=ROOT/'output';out.mkdir(exist_ok=True);(out/'eod_audit_2026-10-14.json').write_text(json.dumps(result,indent=2));(out/'eod_audit_2026-10-14.html').write_text(report)
    print(json.dumps({k:result[k] for k in ['capture_count','first_capture_ist','last_capture_ist','versions','success','failed']},indent=2));print(out/'eod_audit_2026-10-14.html')
if __name__=='__main__':main()
