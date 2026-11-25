"""Build a compact, auditable EOD handoff; never modifies trading evidence."""
from __future__ import annotations
import csv, json, math, re, sqlite3, statistics, zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parent
SESSION='2026-10-09'
DATA=Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-09_with updated scanner filter ')
OUT=ROOT/'output'/f'astra_eod_{SESSION}'
DB=ROOT/'quanttrade_evidence.sqlite3'
IST=ZoneInfo('Asia/Kolkata')

def num(x):
    try:
        v=float(str(x).replace(',','').replace('₹','').strip())
        return v if math.isfinite(v) else None
    except (TypeError,ValueError): return None
def iso_ist(x): return datetime.fromisoformat(x).astimezone(IST).strftime('%Y-%m-%d %H:%M:%S IST') if x else ''
def write_csv(name,rows,fields=None):
    rows=list(rows); fields=fields or (list(rows[0]) if rows else [])
    with (OUT/name).open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(rows)
def normalized(row): return {re.sub(r'^_.*conditional-filters-color$','color',k).lower().strip():v for k,v in row.items()}

OUT.mkdir(parents=True,exist_ok=True)
db=sqlite3.connect(f'file:{DB}?mode=ro',uri=True);db.row_factory=sqlite3.Row

# Capture coverage: one precise gap table for the six collected sources.
coverage=[];gaps=[]
for source, in db.execute("select distinct source from browser_snapshots order by source"):
    times=[datetime.fromisoformat(r[0]) for r in db.execute("select captured_at_utc from browser_snapshots where source=? and captured_at_utc like ? order by captured_at_utc",(source,SESSION+'%'))]
    if not times: continue
    deltas=[(b-a).total_seconds() for a,b in zip(times,times[1:])]
    coverage.append(dict(source=source,snapshots=len(times),first_ist=times[0].astimezone(IST).isoformat(),last_ist=times[-1].astimezone(IST).isoformat(),median_interval_sec=round(statistics.median(deltas),1) if deltas else '',maximum_interval_sec=max(deltas) if deltas else '',gaps_over_120_sec=sum(x>120 for x in deltas)))
    for a,b in zip(times,times[1:]):
        if (b-a).total_seconds()>120:gaps.append(dict(source=source,gap_start_ist=a.astimezone(IST).isoformat(),gap_end_ist=b.astimezone(IST).isoformat(),seconds=(b-a).total_seconds()))
write_csv('capture_coverage.csv',coverage);write_csv('capture_gaps.csv',gaps)

# Alert exports: count field is larger than enumerated Stocks, so quantify truncation.
alert_rows=[]
for fn in ['all_alert_triggers.csv','all_alert_triggers 1-15 to eod.csv']:
    declared=listed=0; times=[]; rows=0
    with (DATA/fn).open(encoding='utf-8-sig',newline='') as f:
        for r in csv.DictReader(f):
            rows+=1; declared+=int(num(r.get('Count')) or 0)
            listed+=len([s for s in re.split('[,;]',r.get('Stocks','')) if s.strip()])
            try: times.append(datetime.strptime(r['Triggered At'],'%a, %b %d, %Y %I:%M %p').replace(tzinfo=IST))
            except ValueError: pass
    alert_rows.append(dict(file=fn,rows=rows,first_ist=min(times).isoformat() if times else '',last_ist=max(times).isoformat() if times else '',declared_symbol_occurrences=declared,enumerated_symbol_occurrences=listed,enumerated_pct=round(100*listed/declared,2) if declared else ''))
write_csv('alert_export_quality.csv',alert_rows)

# EOD endpoint scanner membership and labels. Only essential numeric columns retained.
endpoint=[]; top10_gain=[];top10_loss=[]
for p in sorted(DATA.glob('*.csv')):
    if p.name.startswith('all_alert'):continue
    family=re.sub(r'^[^A-Za-z0-9]+','',p.stem).strip()
    with p.open(encoding='utf-8-sig',newline='') as f:
        rows=[normalized(r) for r in csv.DictReader(f)]
    slim=[]
    for r in rows:
        item=dict(scanner_family=family,symbol=(r.get('symbol') or '').upper(),price=num(r.get('price')),daily_change_pct=num(r.get('% change')),vwap=num(r.get('vwap')),volume_ratio=num(r.get('vo 20 sma - v/smar')),ratio_5m=num(r.get('5m buy/sell qty ratio')),vwap_15m=num(r.get('15m vwap')),ema_15m=num(r.get('15m ema')),supertrend_15m=num(r.get('15m supertrend(7,3)')),market_cap=num(r.get('market cap')),ttm_eps=num(r.get('ttm eps')),roce=num(r.get('as roce')),debt_equity=num(r.get('as debt/equity')))
        endpoint.append(item);slim.append(item)
    if 'TOP GAINER' in family.upper():top10_gain=sorted(slim,key=lambda x:x['daily_change_pct'] if x['daily_change_pct'] is not None else -999,reverse=True)[:10]
    if 'TOP LOSER' in family.upper():top10_loss=sorted(slim,key=lambda x:x['daily_change_pct'] if x['daily_change_pct'] is not None else 999)[:10]
write_csv('scanner_endpoints_compact.csv',endpoint)
labels=[]
for label,items in [('TOP_GAINER_10',top10_gain),('TOP_LOSER_10',top10_loss)]:
    for rank,r in enumerate(items,1):labels.append(dict(label=label,rank=rank,**r))
write_csv('top10_outcome_labels.csv',labels)

# Field availability in the final dashboard snapshot; color-only columns excluded.
snap=db.execute("select id,captured_at_utc from browser_snapshots where source='chartink_dashboard' and captured_at_utc like ? order by id desc limit 1",(SESSION+'%',)).fetchone()
field_counts=Counter();total_rows=0
if snap:
    for r in db.execute('select columns_json from dashboard_row_history where captured_at_utc=? and snapshot_id=?',(snap['captured_at_utc'],snap['id'])):
        total_rows+=1
        for k,v in json.loads(r[0]).items():
            if 'conditional-filters-color' not in k.lower() and v not in ('','NaN',None):field_counts[k]+=1
key_fields=['Ltp','Vwap','15m vwap','15m ema','15m supertrend(7,3)','Prev 15m high','Prev 15m low','5m buy/sell qty ratio','Vo 20 sma - v/smar','Market cap','Ttm eps','As roce','As debt/equity','Stock vs sector %']
write_csv('field_availability.csv',[dict(field=x,available_rows=field_counts[x],total_rows=total_rows,available_pct=round(100*field_counts[x]/total_rows,2) if total_rows else '') for x in key_fields])

# Rule Lab calls and strategy performance. Use frozen exit result for closed rows.
lab=json.loads((ROOT/'rule_lab_report.json').read_text())
lab_calls=[];strategy_summary=[];time_rows=[];combo_rows=[]
gain_symbols={r['symbol'] for r in top10_gain};loss_symbols={r['symbol'] for r in top10_loss}
for s in lab['strategies']:
    calls=s['trials'];closed=[t for t in calls if t.get('result_pct') is not None]
    strategy_summary.append(dict(strategy_id=s['config']['id'],strategy=s['config']['name'],config_hash=s['hash'],calls=len(calls),closed=len(closed),open_or_unresolved=len(calls)-len(closed),stale=sum(bool(t.get('stale')) for t in calls),positive_closed=sum(t['result_pct']>0 for t in closed),negative_closed=sum(t['result_pct']<0 for t in closed),flat_closed=sum(t['result_pct']==0 for t in closed),positive_rate_closed_pct=round(100*sum(t['result_pct']>0 for t in closed)/len(closed),2) if closed else '',mean_closed_pct=round(statistics.mean(t['result_pct'] for t in closed),4) if closed else '',median_closed_pct=round(statistics.median(t['result_pct'] for t in closed),4) if closed else '',profit_protection_reached=sum(bool(t.get('profit_protection_reached')) for t in calls),top10_directional_labels_hit=len({t['symbol'] for t in calls}&(gain_symbols if s['config']['side']=='long' else loss_symbols))))
    buckets=defaultdict(list);combos=defaultdict(list)
    for t in calls:
        dt=datetime.fromisoformat(t['call_time']).astimezone(IST); minute=dt.hour*60+dt.minute
        bucket='09:15-10:30' if minute<630 else ('10:30-12:00' if minute<720 else ('12:00-13:30' if minute<810 else '13:30-15:30'))
        result=t.get('result_pct'); families=' + '.join(t.get('families',[]))
        lab_calls.append(dict(strategy_id=s['config']['id'],strategy=s['config']['name'],config_hash=s['hash'],symbol=t['symbol'],side=t['side'],call_time_ist=iso_ist(t['call_time']),entry=t['entry'],last_ltp=t.get('ltp'),tightest_trail=t.get('stop'),state=t['state'],closed_result_pct=result if result is not None else '',current_since_call_pct=t.get('since_call'),mfe_pct=t.get('mfe'),mae_pct=t.get('mae'),profit_protection_reached=t.get('profit_protection_reached'),stale=t.get('stale'),missing_interval_count=t.get('gaps'),scanner_families=families,eod_label='TOP_GAINER_10' if t['symbol'] in gain_symbols else ('TOP_LOSER_10' if t['symbol'] in loss_symbols else '')))
        buckets[bucket].append(result);combos[families].append(result)
    for bucket,vals in buckets.items():
        c=[x for x in vals if x is not None]
        time_rows.append(dict(strategy=s['config']['name'],time_bucket_ist=bucket,calls=len(vals),closed=len(c),positive_closed=sum(x>0 for x in c),positive_rate_closed_pct=round(100*sum(x>0 for x in c)/len(c),2) if c else '',mean_closed_pct=round(statistics.mean(c),4) if c else ''))
    for combo,vals in combos.items():
        c=[x for x in vals if x is not None]
        if len(vals)>=5:combo_rows.append(dict(strategy=s['config']['name'],scanner_combination=combo,calls=len(vals),closed=len(c),positive_closed=sum(x>0 for x in c),positive_rate_closed_pct=round(100*sum(x>0 for x in c)/len(c),2) if c else '',mean_closed_pct=round(statistics.mean(c),4) if c else ''))
write_csv('rule_lab_strategy_summary.csv',strategy_summary);write_csv('rule_lab_calls.csv',lab_calls);write_csv('rule_lab_time_buckets.csv',time_rows);write_csv('rule_lab_scanner_combinations.csv',sorted(combo_rows,key=lambda r:(r['strategy'],-r['calls'])))

# Active lifecycle: reconstruct observed MFE/MAE from captured quotes after immutable entry.
active=[]
for r in db.execute("select * from opportunity_ledger where session_date=? order by side,entry_ready_utc,symbol",(SESSION,)):
    d=dict(r); payload=json.loads(d['last_payload_json'] or '{}');direction=1 if d['side']=='long' else -1
    points={}
    for q in db.execute("select captured_at_utc,columns_json from dashboard_row_history where captured_at_utc>=? and captured_at_utc<? and symbol=?",(d['entry_ready_utc'],SESSION+'T23:59:59+00:00',d['symbol'])):
        row={k.lower():v for k,v in json.loads(q[1]).items()};price=num(row.get('ltp'))
        if price is not None: points[q[0]]=price
    gains=[direction*(x/d['entry_ltp']-1)*100 for x in points.values()] if d['entry_ltp'] and points else []
    ex=db.execute("select observed_at,ltp,prior_stop from research_exit_events where session_date=? and side=? and symbol=?",(SESSION,d['side'],d['symbol'])).fetchone()
    last_price=(ex['ltp'] if ex else (list(points.values())[-1] if points else num(payload.get('ltp'))))
    final=direction*(last_price/d['entry_ltp']-1)*100 if last_price is not None and d['entry_ltp'] else None
    call_event=db.execute("select rules_version from research_call_events where session_date=? and side=? and symbol=?",(SESSION,d['side'],d['symbol'])).fetchone()
    active.append(dict(side=d['side'],symbol=d['symbol'],rules_version_at_call=(call_event['rules_version'] if call_event else payload.get('rules_version','')),latest_payload_rules_version=payload.get('rules_version',''),grade=payload.get('grade',''),call_time_ist=iso_ist(d['entry_ready_utc']),entry_ltp=d['entry_ltp'],entry_low=d['entry_range_low'],entry_high=d['entry_range_high'],last_or_exit_ltp=last_price,observed_directional_return_pct=round(final,4) if final is not None else '',observed_mfe_pct=round(max(gains),4) if gains else '',observed_mae_pct=round(min(gains),4) if gains else '',profit_protection_reached=(max(gains)>=1 if gains else ''),highest_trail=d['trailing_stop'],terminal_status=d['lifecycle_status'],exit_time_ist=iso_ist(ex['observed_at']) if ex else '',families=' + '.join(payload.get('families',[])),immutable_research_call=bool(call_event)))
write_csv('active_rule_lifecycle_calls.csv',active)

# Latest observed portfolio is contextual evidence, separate from research calls.
dashboard=json.loads((ROOT/'latest_quanttrade_report.json').read_text())
portfolio=dashboard.get('portfolio',[])
write_csv('portfolio_holdings.csv',portfolio)
(OUT/'portfolio_summary.json').write_text(json.dumps(dashboard.get('portfolio_summary',{}),indent=2),encoding='utf-8')

# Evidence-backed narrative used as input, not as Astra's conclusion.
active_strict=[r for r in active if r['immutable_research_call']]
summary=f'''# QuantTrade EOD evidence summary - {SESSION}

## Scope

This packet is a compact extraction from the local SQLite database plus the supplied EOD CSV directory. It does not include the 5+ GB database. All returns are observed snapshot returns before brokerage, tax, spread and slippage. No execution fill is asserted.

## Capture audit

- Chartink dashboard: {next(x['snapshots'] for x in coverage if x['source']=='chartink_dashboard')} snapshots, median spacing {next(x['median_interval_sec'] for x in coverage if x['source']=='chartink_dashboard')} seconds.
- Material dashboard gap: {next(x['gap_start_ist'] for x in gaps if x['source']=='chartink_dashboard')} to {next(x['gap_end_ist'] for x in gaps if x['source']=='chartink_dashboard')} ({next(x['seconds'] for x in gaps if x['source']=='chartink_dashboard')/60:.1f} minutes).
- Latest source capture extends after market close; only correctly ordered session observations may be used for entry/exit claims.
- Alert exports enumerate {alert_rows[0]['enumerated_pct']}% and {alert_rows[1]['enumerated_pct']}% of their declared symbol occurrences. Do not treat the Stocks strings as complete membership.
- Final scanner CSVs are capped at 50 rows each (weekly bull has 46). They are endpoint samples, not the NSE universe.
- Current [0] intraday bars may be forming. Per-widget candle completion is unavailable.

## Active rule evidence

- Opportunity lifecycle rows: {len(active)}. These include legacy/current shadow versions and must not be pooled blindly.
- Immutable strict research calls: {len(active_strict)}. This is the primary current-rule sample, far too small for a production conclusion.
- Active lifecycle MFE/MAE was reconstructed only from captured LTP observations after fixed call time. The 42.6-minute gap can hide extrema and stop crossings.

## Portfolio context

- Latest observed portfolio summary: current value {dashboard.get('portfolio_summary',{}).get('current_value','unavailable')}; invested {dashboard.get('portfolio_summary',{}).get('invested_value','unavailable')}; overall P&L {dashboard.get('portfolio_summary',{}).get('overall_pnl','unavailable')}; today's P&L {dashboard.get('portfolio_summary',{}).get('today_pnl','unavailable')}.
- Portfolio holdings: {len(portfolio)}. Treat these as observed dashboard values, not broker-verified executions. Keep portfolio risk analysis separate from scanner win rates.

## Four Rule Lab experiments

'''
for r in strategy_summary:
    summary+=f"- {r['strategy']}: {r['calls']} calls; {r['closed']} closed; {r['open_or_unresolved']} open/unresolved; {r['stale']} stale; closed positive rate {r['positive_rate_closed_pct']}%; mean closed {r['mean_closed_pct']}%; protection reached {r['profit_protection_reached']}; directional Top-10 labels hit {r['top10_directional_labels_hit']}.\n"
summary+='''
These variants were introduced during the same session and are unvalidated. Their high call counts show they are discovery experiments, not a curated five-name shortlist. Open/stale rows are excluded from closed rates. Overlapping strategies and symbols are not independent trades.

## Initial pattern flags for Astra to verify

1. Long experiments were less weak than shorts, but medians and sample composition matter more than a point positive rate. Long Breakout had a small positive mean closed return while its median was negative; a few large winners likely dominate.
2. Both short experiments had negative mean and low positive closed rates. Test whether bearish entry evidence was arriving after downside extension, or whether 15m VWAP was an unsuitable short stop/entry anchor.
3. Stale/unresolved rows are substantial because symbols can disappear from all scanners. Do not label these as wins, losses or valid EOD holds.
4. Scanner-family overlap is correlated evidence: Breakout and Volume Blast share volume logic. Count structure, momentum, executed flow and participation groups, not scanner names.
5. Endpoint Top Gainer/Loser membership is an outcome label only. Require call_time < outcome observation and never use the endpoint list as proof of entry availability.
6. Compare early versus late time buckets and exact family combinations only when n is shown. Treat today as hypothesis generation, not threshold optimization.

## Governance

- Missing required inputs fail or remain UNKNOWN; never infer.
- A call reaching +1% observed MFE is labelled profit-protection reached even if its later stop is hit; it is not automatically booked profit.
- Minimum 10 comparable sessions before production-rule review; minimum 18-session walk-forward evidence before automated execution discussion.
'''
(OUT/'evidence_summary.md').write_text(summary,encoding='utf-8')

prompt=f'''# QUANTTRADE AI - ASTRA EOD RESEARCH COUNCIL - {SESSION}

Use GPT-6 Astra with high reasoning. Work from the attached compact packet; do not request or attempt to ingest the 5+ GB SQLite database unless a specific missing fact cannot be answered from the packet. Start by reading `evidence_summary.md`, then the summary CSVs, then drill into call-level rows only for claims you make.

## Role and objective

Act as a skeptical quantitative research council for an NSE life-cycle decision-support product. The product supports intraday first, with multi-day continuation only when evidence persists. It is research-only: do not place orders, promise returns, or promote a rule automatically.

Determine what today's evidence actually supports, why calls were late/weak/reversing, which rule components deserve retention or testing, and how to reduce tomorrow's shortlist to genuinely monitorable candidates without outcome leakage.

## Files and authority order

1. `evidence_summary.md` - scope, known gaps and hypotheses to verify.
2. `capture_coverage.csv`, `capture_gaps.csv`, `alert_export_quality.csv`, `field_availability.csv` - data-quality gate.
3. `active_rule_lifecycle_calls.csv` - existing lifecycle evidence; separate versions and prioritize rows where `immutable_research_call=True`. `rules_version_at_call` is authoritative; a different latest payload version shows the card was later re-evaluated under another configuration.
4. `rule_lab_strategy_summary.csv`, `rule_lab_time_buckets.csv`, `rule_lab_scanner_combinations.csv` - aggregate experimental comparisons.
5. `rule_lab_calls.csv` - call-level Rule Lab evidence.
6. `top10_outcome_labels.csv`, `scanner_endpoints_compact.csv` - EOD outcome labels and endpoint membership, never proof of an early signal.
7. `portfolio_summary.json`, `portfolio_holdings.csv` - observed holdings context, separate from signal performance.
8. `rules_*.json` - exact experimental rules.

If fields conflict, use the higher-authority file above and report the conflict. Do not silently repair, infer or backfill missing data.

## Required analysis

1. Audit coverage first: session window, 42.6-minute gap, interval spacing, alert truncation, capped endpoint exports, missing columns, forming-bar/repaint risk and stale symbols. State which outcome questions cannot be answered reliably.
2. Report existing strict calls separately from legacy lifecycle rows. For every strict call give symbol, side, rule version, fixed call time IST, fixed entry, last/exit LTP, observed MFE, observed MAE, highest trail, +1% protection status, terminal state and observed return. Do not call current mark-to-market a realized result.
3. Compare each Rule Lab strategy using calls, closed denominator, open/unresolved, stale count, positive/negative/flat closed counts, mean and median closed return, +1% protection rate and directional Top-10 recall. Include n beside every percentage.
4. Inspect distribution, not only mean: identify whether a few winners dominate; report median, tails and at least the five largest positive and negative closed outcomes per strategy.
5. Analyze time buckets and exact scanner-family combinations. Require n>=10 for a directional observation; label smaller groups anecdotal. Do not count overlapping scanners as independent confirmations.
6. Analyze Top 10 gainers and Top 10 losers separately. For each, state whether a qualifying call existed before the endpoint, first call time, strategy, entry and subsequent observed path. `No captured call` is a valid result. Never reverse-engineer an entry from EOD membership.
7. Classify failures into: late entry/extension, false structure, weak executed flow, inadequate participation/liquidity, conflicting higher timeframe, stale/missing quote, stop-anchor problem, or unclassifiable due to missing data. Quantify each category where possible.
8. Test these hypotheses rather than accepting them: Long Breakout may be right-skewed but median-negative; short variants may be late or badly anchored; 15m VWAP may trail too slowly; the daily-volume proxy may be time-of-day biased; disappearance from scanners breaks lifecycle monitoring.
9. Recommend no more than three candidate rule changes. Express each as explicit AND/OR pseudocode and a JSON-compatible patch. Every proposal must identify required columns, intended side/timeframe, leakage risk, expected mechanism, rejection criteria and required sample. Prefer one-variable-at-a-time experiments over combining today's winners.
10. Review portfolio context separately: concentration, largest observed winners/losers, today's P&L contribution and any symbol overlap with exit/reversal evidence. Do not mix holding P&L with scanner returns.
11. End with KEEP, TEST, REJECT, REQUIRED DATA and TOMORROW'S SHADOW PLAN. Production change remains prohibited with fewer than 10 comparable sessions; automated execution discussion requires 18-session walk-forward evidence.

## News/sentiment layer (bounded)

Only after the technical audit, optionally search dated material news for at most 12 symbols that materially affected the conclusions. Retain symbol, headline, event time, source URL, polarity, confidence and expiry. News is context, never a technical override. Exclude undated, generic or unmatched headlines.

## Output format

Produce a concise decision memo, maximum roughly 12 pages equivalent. Use tables for evidence. Every conclusion must cite its packet file and sample size. Clearly separate fact, calculation, inference and proposal. Do not reveal private chain-of-thought; provide concise reasons and reproducible calculations. Include a final machine-readable JSON block containing strategy verdicts, failure counts and proposed rule patches.
'''
(OUT/'ASTRA_PROMPT.md').write_text(prompt,encoding='utf-8')
for p in sorted((ROOT/'rule_lab').glob('rules*.json')):(OUT/p.name).write_text(p.read_text(),encoding='utf-8')

manifest={'session':SESSION,'created_at_ist':datetime.now(IST).isoformat(),'source_database':str(DB),'source_directory':str(DATA),'files':sorted(p.name for p in OUT.iterdir()),'notes':['Read-only extraction','No brokerage/slippage model','No order execution','Top lists are outcome labels only']}
(OUT/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
zip_path=ROOT/'output'/f'QUANTTRADE_ASTRA_EOD_PACKET_{SESSION}.zip'
with zipfile.ZipFile(zip_path,'w',zipfile.ZIP_DEFLATED) as z:
    for p in sorted(OUT.iterdir()):z.write(p,p.name)
print(OUT);print(zip_path)
