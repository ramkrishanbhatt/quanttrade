"""Supplement today's fixed DB audit with uploaded CSVs and flow diagnostics."""
import csv,json,html,statistics
from datetime import datetime
from pathlib import Path
from collections import Counter, defaultdict
R=Path(__file__).resolve().parent;O=R/'output/council_2026-10-13'
S=Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-11_with updated scanner filter ')
def number(v):
    try:return float(str(v).replace(',',''))
    except (ValueError,TypeError):return None
def read(p):return list(csv.DictReader(p.open(encoding='utf-8-sig')))
def write(name,rs):
    if not rs:return
    with (O/name).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rs[0]));w.writeheader();w.writerows(rs)
def table(rs):
    if not rs:return '<p>No evidence.</p>'
    return '<table><tr>'+''.join('<th>'+html.escape(k)+'</th>' for k in rs[0])+'</tr>'+''.join('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in r.values())+'</tr>' for r in rs)+'</table>'
calls=read(O/'immutable_calls.csv');flow=read(O/'call_flow_and_quantity.csv');audit=[];exportlabels=[]
alert_events={};alert_duplicate_rows=0;alert_conflicting_rows=[];exports_by_symbol=defaultdict(list)
db_labels={r['symbol']:r for r in read(O/'first_observations.csv')}
for p in S.glob('*.csv'):
    rs=read(p);dates=Counter(r.get('Date',r.get('Triggered At','')) for r in rs)
    if 'alert' in p.name:
        ordered=sorted(datetime.strptime(t,'%a, %b %d, %Y %I:%M %p') for t in dates)
        first_time=ordered[0].isoformat()+' IST' if ordered else ''
        last_time=ordered[-1].isoformat()+' IST' if ordered else ''
        for r in rs:
            key=(r.get('Alert Name'),r.get('Triggered At'))
            if key in alert_events:
                if alert_events[key]==r:alert_duplicate_rows+=1
                else:alert_conflicting_rows.append(dict(alert=key[0],time=key[1],file=p.name))
            else:alert_events[key]=r
    else:
        first_time=min(dates) if dates else '';last_time=max(dates) if dates else ''
        for r in rs:exports_by_symbol[r.get('Symbol')].append(dict(r,source_file=p.name))
    count=sum(number(r.get('Count')) or 0 for r in rs) if 'alert' in p.name else None
    enumerated=sum(len([s for s in r.get('Stocks','').split(',') if s.strip()]) for r in rs) if count is not None else None
    audit.append(dict(file=p.name,rows=len(rs),minimum_date_text=first_time,maximum_date_text=last_time,declared_occurrences=count,enumerated_occurrences=enumerated,enumerated_pct=round(100*enumerated/count,2) if count else None))
    if 'GAINER' in p.name or 'LOSER' in p.name:
        side='long' if 'GAINER' in p.name else 'short'
        usable=[r for r in rs if number(r.get('% change')) is not None and r.get('Symbol')!='INDIAVIX']
        for r in sorted(usable,key=lambda x:number(x['% change']),reverse=side=='long')[:10]:
            match=next((c for c in calls if c['symbol']==r['Symbol'] and c['side']==side),None)
            q=number(r.get('Ltp'));b=number(r.get('5m buy qty'));s=number(r.get('5m sell qty'))
            observed=db_labels.get(r['Symbol'],{})
            exportlabels.append(dict(label='GAINER' if side=='long' else 'LOSER',symbol=r['Symbol'],export_time=r['Date'],daily_change_pct=number(r['% change']),ltp=q,executed_buy_qty=b,executed_sell_qty=s,computed_ratio=round(b/s,6) if s and b is not None else None,first_db_seen_ist=observed.get('first_seen_ist','UNKNOWN:see DB history'),first_db_ltp=observed.get('first_ltp'),main_call_ist=match['call_ist'] if match else '',main_families=match['families'] if match else '',main_fixed_entry=number(match['entry']) if match else None,main_frozen_exit_pct=number(match['result']) if match else None,call_to_export_pct=round((1 if side=='long' else -1)*(q/float(match['entry'])-1)*100,4) if match and q else None,outcome_status='EXPORTED_ENDPOINT_SAMPLE_NOT_OFFICIAL_NSE_CLOSE_OR_FILL'))
write('csv_source_audit.csv',audit);write('export_top20.csv',exportlabels)
unique_alerts=list(alert_events.values())
declared=sum(number(r.get('Count')) or 0 for r in unique_alerts)
enumerated=sum(len([s for s in r.get('Stocks','').split(',') if s.strip()]) for r in unique_alerts)
alert_audit=dict(unique_alert_events=len(unique_alerts),exact_duplicate_rows=alert_duplicate_rows,conflicting_event_rows=len(alert_conflicting_rows),declared_occurrences=declared,enumerated_occurrences=enumerated,enumerated_pct=round(100*enumerated/declared,2) if declared else None,membership_complete=False)
(O/'alert_union_audit.json').write_text(json.dumps(alert_audit,indent=2))
write('alert_event_conflicts.csv',alert_conflicting_rows)
endpoint_marks=[]
for c in calls:
    samples=exports_by_symbol[c['symbol']]
    prices={number(r.get('Ltp')) for r in samples if number(r.get('Ltp')) is not None}
    price=next(iter(prices)) if len(prices)==1 else None
    sign=1 if c['side']=='long' else -1;entry=number(c['entry']);exit_price=number(c['exit_ltp'])
    endpoint_marks.append(dict(symbol=c['symbol'],side=c['side'],call_ist=c['call_ist'],fixed_entry=entry,frozen_exit_pct=number(c['result']),export_ltp=price,export_source_times=' | '.join(sorted({r['Date'] for r in samples})),source_rows=len(samples),price_conflict=len(prices)>1,call_to_export_pct=round(sign*(price/entry-1)*100,4) if price and entry else None,after_exit_pct=round(sign*(price/exit_price-1)*100,4) if price and exit_price else None,status='CONFLICT' if len(prices)>1 else 'ENDPOINT_MARK_ONLY' if price else 'UNAVAILABLE'))
write('call_export_endpoint_marks.csv',endpoint_marks)
diagnostics=[]
lookup={(r['symbol'],r['side']):r for r in calls}
for f in flow:
    b=number(f['buy_qty']);s=number(f['sell_qty']);c=lookup[(f['symbol'],f['side'])];entry=number(c['entry'])
    total=b+s if b is not None and s is not None else None
    diagnostics.append(dict(symbol=f['symbol'],side=f['side'],call_ist=f['call_ist'],buy_qty=b,sell_qty=s,executed_total_qty=total,executed_notional_proxy=round(total*entry,2) if total is not None and entry else None,buyer_share_pct=round(100*b/total,2) if total and b is not None else None,seller_share_pct=round(100*s/total,2) if total and s is not None else None,reported_ratio=f['reported_ratio'],computed_ratio=f['computed_ratio'],return_signal_pct=c['result'],last_mark_pct=c['last_mark_return'],state=c['state'],activity_caution='TOTAL_EXECUTED_QTY_LE_1' if total is not None and total<=1 else '',precision_status='NOT_VERIFIED'))
write('flow_strength_diagnostics.csv',diagnostics)
write('short_calls.csv',[c for c in calls if c['side']=='short'])
asof=json.loads((O/'summary.json').read_text())['last_ist']
sec='<h2>Uploaded CSV audit</h2><p>Folder label is 10-11 but actual row dates are 13 Oct 2026. Export timestamp text is preserved; these endpoint samples do not establish official closing prices or the missing intraday path. Stocks lists may be truncated. Indices/funds occur in alert strings: instrument universe needs verified filtering.</p>'+table(audit)+'<h3>Alert union, deduplicated by scanner and trigger time</h3>'+table([alert_audit])+'<h2>Export top 10 gainers and losers at their stated endpoint</h2><p>These are rankings within the supplied capped scanner samples. Call-to-export marks can follow an already frozen exit; they are not booked returns.</p>'+table(exportlabels)+'<h2>Every main call matched to exported endpoint quotes</h2><p>Price disagreements across scanner CSVs are rejected. Missing symbols remain unavailable. Endpoint quotes cannot prove which stop was crossed first.</p>'+table(endpoint_marks)+'<h2>Executed-flow strength: quantity matters alongside ratio</h2>'+table(diagnostics)+'<h2>Position-size calculator</h2><p>Qty ref in existing cards is average trade size, not your order size. Enter your own budgets/caps. Calculation is a research estimate; broker eligibility, margin and actual liquidity must be checked. Gaps can exceed planned risk. No inputs or orders are sent anywhere.</p>'
sec+='''<form id="sizing"><label>Side <select id="side"><option>long</option><option>short</option></select></label> <label>Entry ₹ <input id="entry" type="number" step="any" required></label> <label>Stop ₹ <input id="stop" type="number" step="any" required></label><br><label>Risk budget ₹ <input id="risk" type="number" step="any" required></label> <label>Max notional ₹ <input id="budget" type="number" step="any" required></label> <label>Max quantity cap <input id="cap" type="number" step="1" required></label><br><label>Lot step <input id="lot" type="number" step="1" value="1" required></label> <label>Cost/slippage allowance per share ₹ <input id="cost" type="number" step="any" value="0" required></label><button>Calculate</button></form><p id="answer"></p><script>document.getElementById('sizing').addEventListener('submit',function(e){e.preventDefault();const v=id=>Number(document.getElementById(id).value);let p=v('entry'),s=v('stop'),r=v('risk'),b=v('budget'),cap=v('cap'),lot=v('lot'),cost=v('cost');let side=document.getElementById('side').value;let d=side==='long'?p-s:s-p;let out=document.getElementById('answer');if(![p,s,r,b,cap,lot,cost].every(Number.isFinite)||Math.min(p,s,r,b,cap,lot)<=0||cost<0||d<=0||!Number.isInteger(cap)||!Number.isInteger(lot)){out.textContent='Check positive budgets, integer caps, and correct-sided stop.';return;}let q=Math.floor(Math.min(r/(d+cost),b/p,cap)/lot)*lot;out.textContent='Research quantity: '+q+' shares · Planned risk including allowance: ₹'+(q*(d+cost)).toFixed(2)+' · Notional: ₹'+(q*p).toFixed(2)+' · Actual margin/fill/liquidity remain to verify.';});</script>'''
sec=sec.replace('<label>Max notional ₹','<label>Remaining daily risk ₹ <input id="daily" type="number" step="any" required></label> <label>Max notional ₹')
sec=sec.replace("r=v('risk'),b=v('budget')","r=Math.min(v('risk'),v('daily')),b=v('budget')")
target=O/'EOD_COUNCIL_2026-10-13.html';report=target.read_text().split('<hr><p>Supplement to database snapshot ')[0].split('<!-- SUPPLEMENT -->')[0];report+='<!-- SUPPLEMENT --><hr><p>Supplement to database snapshot '+asof+' IST.</p>'+sec;report+='<p><a href="RFC_RATIO_QUANTITY_2026-10-13.md">Council interpretation and next-session checklist</a> · <a href="rules_patch_proposal.json">Disabled JSON proposal</a></p>';target.write_text(report)
print(json.dumps({'exports':audit,'tiny_activity':[r for r in diagnostics if r['activity_caution']],'top20':exportlabels},indent=2))
