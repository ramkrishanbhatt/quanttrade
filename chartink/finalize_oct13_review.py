"""Build a reviewable EOD council packet from the fixed read-only audit outputs."""
import csv
import hashlib
import html
import json
import shutil
import sqlite3
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

R = Path(__file__).resolve().parent
O = R / 'output/council_2026-10-13'
M = R / 'output/personal_master_2026-10-13'
S = Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-11_with updated scanner filter ')
def read(name):
    with (O/name).open(newline='') as f:
        return list(csv.DictReader(f))
def num(x):
    return float(x) if x not in ('', None) else None
def table(rows):
    if not rows:return '<p>No observations.</p>'
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+html.escape(k)+'</th>' for k in rows[0])+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+html.escape(str(v if v is not None else 'UNKNOWN'))+'</td>' for v in r.values())+'</tr>' for r in rows)+'</tbody></table></div>'
def mdtable(rows):
    if not rows:return 'No observations.'
    clean=lambda x:str(x if x is not None else 'UNKNOWN').replace('|',' / ')
    return '\n'.join(['| '+' | '.join(rows[0])+' |','|'+'|'.join('---' for _ in rows[0])+'|']+['| '+' | '.join(clean(v) for v in r.values())+' |' for r in rows])
def section(title, text):return '<h2>'+html.escape(title)+'</h2>'+text
def p(text):return '<p>'+html.escape(text)+'</p>'

s=json.loads((O/'summary.json').read_text())
alerts=json.loads((O/'alert_union_audit.json').read_text())
calls=read('immutable_calls.csv'); labels=read('export_top20.csv'); marks=read('call_export_endpoint_marks.csv')
main=s['main'][0]
overview=[dict(Side=r['group'].replace('MAIN ','').replace('ALL MAIN — signal exits only','Combined'),Calls=r['n'],Exits=r['closed'],Positive=r['wins'],Negative=r['losses'],Unresolved=r['unresolved'],Closed_positive_pct=r['win_pct'],Mean_closed_pct=r['mean_pct'],Protection_reached=r['protected']) for r in s['main'][:3]]
gainers=[dict(Symbol=r['symbol'],Day_pct=r['daily_change_pct'],First_DB_IST=r['first_db_seen_ist'][11:],Call_IST=r['main_call_ist'][11:] or 'NO MAIN CALL',Entry=r['main_fixed_entry'] or None,Export_LTP=r['ltp'],Call_to_export_pct=r['call_to_export_pct'] or None,Frozen_exit_pct=r['main_frozen_exit_pct'] or None) for r in labels if r['label']=='GAINER']
losers=[dict(Symbol=r['symbol'],Day_pct=r['daily_change_pct'],First_DB_IST=r['first_db_seen_ist'][11:],Short_call=r['main_call_ist'][11:] or 'NO MAIN CALL',Export_LTP=r['ltp']) for r in labels if r['label']=='LOSER']
shorts=[dict(Symbol=r['symbol'],Call_IST=r['call_ist'][11:],Entry=r['entry'],Last_DB_LTP=r['last_ltp'],Last_quote_IST=r['last_quote_ist'][11:],Exit_IST=r['exit_ist'][11:] or None,Frozen_pct=num(r['result']),MFE_pct=r['mfe'],MAE_pct=r['mae'],Tightest_stop=r['tightest_recorded_stop'],Protection=r['protection_label'],State=r['state']) for r in calls if r['side']=='short']
positive=[dict(Symbol=r['symbol'],Side=r['side'],Call_IST=r['call_ist'][11:],Entry=r['entry'],Exit_IST=r['exit_ist'][11:],Exit_LTP=r['exit_ltp'],Frozen_pct=r['result'],MFE_pct=r['mfe'],Confluence=r['families']) for r in calls if num(r['result']) is not None and num(r['result'])>0]
protected_closed=[r for r in calls if r['protected']=='True' and r['result']]
protected_losses=sum(float(r['result'])<0 for r in protected_closed)
todaylab=[dict(Rule=r['group'],Calls=r['n'],Closed=r['closed'],Positive=r['wins'],Unresolved=r['unresolved'],Closed_positive_pct=r['win_pct'],Mean_closed_pct=r['mean_pct'],Median_closed_pct=r['median_pct'],Stale=r['stale'],Hash=r['hash']) for r in s['lab'] if r['session']==s['session']]
with sqlite3.connect(f'file:{R/"quanttrade_evidence.sqlite3"}?mode=ro',uri=True) as db:
    history=[dict(Session=a,Immutable_calls=b) for a,b in db.execute('select session_date,count(*) from research_call_events group by session_date order by session_date')]
    sources=[dict(Source=a,Captures_all_dates=b,Latest_capture_IST=datetime.fromisoformat(c).astimezone(ZoneInfo('Asia/Kolkata')).isoformat()) for a,b,c in db.execute('select source,count(*),max(captured_at_utc) from browser_snapshots group by source')]

coverage=(f"Session 13 October 2026. Database market-hour observations: {s['snapshots']} captures from {s['first_ist']} to {s['last_ist']} IST; median spacing {s['median_spacing_seconds']} seconds. Six gaps exceed three minutes, including 26.02, 16.68, 32.12 and 37.85 minutes in the afternoon. The last 27 minutes 42 seconds to 15:30 are absent from the market-hour DB path. There are {s['quote_conflict_symbol_snapshots']} conflicting symbol/snapshot observations. Later after-market page captures do not establish historical price paths or executable stops.")
exports=(f"All twelve scanner files contain 50 rows stamped 13th Oct'26 3:29:00 (the export display lacks an AM/PM marker; interpreted as the session's 15:29 endpoint, consistent with the supplied EOD package). Alert files cover 09:20–13:15 and 13:15–15:30. Their union contains {alerts['unique_alert_events']} scanner/time events, {alerts['exact_duplicate_rows']} exact duplicate rows and {alerts['conflicting_event_rows']} conflicting events. Only {alerts['enumerated_occurrences']:,} of {int(alerts['declared_occurrences']):,} declared symbol occurrences are enumerated ({alerts['enumerated_pct']}%). A missing symbol in an alert string is not evidence it failed. Export prices match {sum(bool(r['export_ltp']) for r in marks)}/187 main calls; the other 120 lack a usable endpoint quote. Folder date 10-11 is not the session date.")
interpretation=("The 8.62% closed positive rate is 5/58 recorded signal exits. The negative rate is 53/58 = 91.38%. Across all 187 calls, positive exits account for 2.67%, negative exits 28.34%, and unresolved calls 68.98%. Closed exits are strongly selected toward stop events; these percentages cannot estimate a complete strategy win rate. Mean closed signal return is −0.9170% before costs. Actual portfolio return is UNKNOWN without fills, quantities and costs. All 129 unresolved ledger rows are marked DATA STALE at report time.")
patterns=[
    dict(Finding='Exit protection is a priority',Evidence=f'{main["protected"]}/187 calls reached +1% observed pre-exit MFE. Of {len(protected_closed)} such calls with recorded exits, {protected_losses} exited negative.',Decision='Keep milestone forever; verify monotonic trail after qualification loss. Do not retroactively replace observed exits with ideal fills.'),
    dict(Finding='Three scanner names did not establish an edge',Evidence='Early + Breakout + Institutional: 33 calls, 13 exits, 2 positive (15.38%), mean −0.3522%. Early + Breakout: 87 calls, 21 exits, 1 positive (4.76%), mean −1.3041%.',Decision='Different samples and heavy censoring; no statistical promotion. Count structure, flow and volume once.'),
    dict(Finding='Legacy short timing is unsuitable for the requested opening model',Evidence='8 shorts, 3 exits, 0 positive; all Grade 2 Risk-Off + weekly bear cross. No main short among the 10 sampled endpoint losers.',Decision='Test a completed opening impulse short independently of weekly fresh-cross membership; no later-short assumption.'),
    dict(Finding='A ratio can look extreme on negligible activity',Evidence='ZFSTEERING entry snapshot: buyer quantity 0, seller quantity 1, ratio 0 (n=1 example).',Decision='Require validated same-candle quantities and a capacity policy. Do not select a new share-count threshold from this example.'),
    dict(Finding='Morning vs noon is not a winning filter',Evidence='Long 09–10: 63 calls/24 exits/3 positive; 10–11:42/20/1; 11–12:27/5/0; 12–13:44/6/1. Every resolved bucket mean is negative.',Decision='Keep the user-selected windows as hypotheses; no optimization from one session.'),
    dict(Finding='Endpoint winners and current flow differ',Evidence='4/10 sampled top gainers had main long calls; 0/10 sampled losers had main shorts. Some high day-return gainers show zero recent buy quantity.',Decision='Daily return and 5m flow have different clocks. Endpoint labels never supply an early entry.'),
    dict(Finding='Lab variants remain unvalidated',Evidence='All seven Oct13 variants have negative mean and median closed returns; matched Before14 variants have the same closed sample as their parent today.',Decision='Do not double-count correlated/duplicate variants. Historical session/hash tables remain separate.'),
]
unknowns=[
    dict(Item='Completed bars and offsets',Status='UNKNOWN per widget',Effect='Stored [0] data cannot certify first5m completion or replay the proposed opening model.'),
    dict(Item='Quotes after scanner disappearance / inside gaps',Status='Unavailable',Effect='True extrema, stop order and EOD resolution cannot be reconstructed.'),
    dict(Item='NSE equity universe, tick size, product eligibility',Status='Not fully verified',Effect='INDIAVIX is excluded from exported stock-label tables; remaining instrument classification still needs a master.'),
    dict(Item='NIFTY/sector relative returns',Status='UNKNOWN aligned series and symbol-sector mapping',Effect='Raw Moneycontrol pages do not authorize synchronized relative-strength scores.'),
    dict(Item='Fundamentals',Status='Values may exist; release time, units and sector comparability unverified',Effect='No point-in-time historical hard screening or blanket bank ROCE/debt rule.'),
    dict(Item='News facts and availability',Status='News leads require original filing and ingestion-time verification',Effect='No retrospective sentiment upgrade of an earlier call.'),
    dict(Item='Flow precision, trade counts, liquidity',Status='Precision contract and completed 5m counts/spread/depth incomplete',Effect='Average trade size is not personal position size; ratio is not tradable capacity.'),
    dict(Item='Corporate actions / official close / fills and costs',Status='Not certified',Effect='Extreme day moves and gross snapshot marks are not execution outcomes.'),
    dict(Item='Delivery % / stock-vs-sector formula',Status='Quarantined pending formula verification',Effect='Do not score a label without verified calculation direction and inputs.'),
]
freeze=[
    dict(Layer='Scanners',Stable_definition='Opening Impulse Long; Opening Impulse Short; Later Long Continuation; symmetric long-exit/short-cover warnings. Exact completed-bar offsets and AND groups frozen.',Acceptance='Saved expressions reopened and compared; native indicator support verified; old scanners preserved.'),
    dict(Layer='Column design',Stable_definition='Fixed first5m and completed5/15m OHLC, VWAP, executed quantities/ratio, volume/SMA; prior daily/weekly context; fundamental raw fields. Version every alias, unit and clock.',Acceptance='Capture same-candle fields, availability/end time and precision. Extra display colors cannot change semantics.'),
    dict(Layer='Hard admission',Stable_definition='Verified instrument/session/quote, completed setup, meaningful capacity, no conflicts, valid stop; extension ≤2% and initial risk ≤2% independently.',Acceptance='Cannot satisfy missing mandatory fields by score. Capacity budget remains user-specific and unresolved until configured.'),
    dict(Layer='Fundamental context',Stable_definition='Intraday quality/risk overlay; required review for carry. Confirmed halt/distress/corporate-action exclusions are hard data gates.',Acceptance='Do not turn positive EPS/ROCE/low debt into bearish evidence or use bank ratios without a sector profile. Numeric hard intraday fundamental thresholds are not justified by this sample.'),
    dict(Layer='News and regime',Stable_definition='Dated symbol-matched facts, URL, availability, polarity, confidence, expiry; aligned NIFTY/sector series.',Acceptance='Moneycontrol can identify a lead; original disclosure confirms the fact. No sentiment override of a failed setup.'),
    dict(Layer='Python lifecycle',Stable_definition='Freeze call; prior-stop check first; trail after membership loss; +1% milestone persists; first exit freezes return; post-exit movement uses exit price as denominator.',Acceptance='Continuous quote coverage, direction symmetry, time exit, no price backfill or inferred fills.'),
    dict(Layer='Ten-session cohort',Stable_definition='Freeze scanner + columns + parser + rules + rank + windows + stop/exit policy + costs under a combined hash.',Acceptance='Five-session diagnostic checkpoint; ≥10 comparable sessions for review with sufficient outcomes; ≥18 walk-forward before automation discussion.'),
]
news=[dict(symbol='VIKRAN',headline_summary='Reported subsidiary solar-project financing facility with IREDA.',publication_ist='2026-10-13 06:28',url='https://www.moneycontrol.com/news/business/markets/stocks-to-watch-today-hcl-technologies-rbl-bank-bank-of-india-plastiblends-ircon-international-polycab-india-goodluck-defence-in-focus-on-13-october-14050480.html',polarity='Positive financing context; interpretation',confidence='MEDIUM: dated secondary report; original filing not retrieved',expiry_ist='2026-10-13 15:30',status='RESEARCH_LEAD_EXPIRED; NOT ADMISSION INPUT',first_local_availability='UNKNOWN; identified during EOD review')]
(O/'news_review_leads.json').write_text(json.dumps(news,indent=2))
conclusion=("KEEP the three proposed setups and explicit technical/flow/volume meanings. TEST them under one verified frozen implementation after the data and lifecycle checks pass. REJECT promotion of any current variant, scanner-count confidence, tiny-quantity ratio strength, idealized trailing profits and outcome-driven daily threshold changes. REQUIRED SAMPLE: at least ten comparable full sessions with enough resolved calls and realistic costs; five is a diagnostic checkpoint and eighteen-session walk-forward evidence precedes automated execution discussion. Today is not a qualifying full-coverage session for the new baseline.")
fundamental=("Your preference for stable hard scanners is sensible. I would make the technical setup and verified security-risk exclusions hard. I do not recommend adding arbitrary EPS/ROCE/debt hurdles to both long and short intraday entries: the available evidence does not validate them, and strong issuer fundamentals do not imply a short signal. Keep those fields stable as quality/context, and require a separate fundamental/event review for multiday carry. The existing blueprint documents this distinction; no new threshold has been fitted to today's winners.")
freeze_note=("After implementation acceptance, keep the baseline rules.json unchanged for the ten-session cohort too. A small rule edit can change admission, ranking or exits and invalidate the comparison. Record new ideas in disabled proposals, or run one separately hashed shadow variant with the unchanged baseline. Necessary bug/data fixes retain old evidence and begin a new comparable cohort. Ten calendar files or ten days with large gaps do not equal ten comparable sessions. This is a stable specification, not a promise never to repair an error.")
council=("Independent ratio/quantity council reviewed timing, fundamental interpretation and the freeze contract. It agreed that 2% extension and 2% stop risk are separate, completed first5m data must actually be available before an opening call, scanner disappearance must not stop lifecycle monitoring, and current schema2 is disabled/incompatible with the old evaluator. The earlier skill Batch1 rolling breakout/breakdown specification conflicts with the newer fixed opening-impulse design. For this proposed build, the master Oct13 RFC plus this addendum supersede the earlier Batch1 strategy details; preserve its account/isolation procedures. No Chartink filters or active production rules were changed in this review.")

md='# Final EOD council and ten-session baseline — 13 October 2026\n\n'
md+='## Decision\n\nNo current variant has demonstrated a dependable edge. Finalize a testable baseline, repair observation/lifecycle gaps, then measure it without daily tuning.\n\n'+interpretation+'\n\n'+mdtable(overview)
md+='\n\n## Capture and export audit\n\n'+coverage+'\n\n'+exports+'\n\n'+mdtable(s['gaps'])
md+='\n\n## Recorded positive exits\n\n'+mdtable(positive)+'\n\n## Top ten sampled gainers\n\nExport timestamp 13 October, displayed 3:29 (session endpoint interpreted 15:29). Day percentage and LTP are separate exported fields. Call-to-export marks are not fill returns.\n\n'+mdtable(gainers)
md+='\n\n## Top ten sampled losers\n\nKnown non-equity INDIAVIX was excluded; these are capped scanner samples, not verified full NSE rankings. None had a main short call.\n\n'+mdtable(losers)
md+='\n\n## Every primary short\n\n'+mdtable(shorts)+'\n\n## Patterns with denominators\n\n'+mdtable(patterns)+'\n\n## Rule Lab today\n\n'+mdtable(todaylab)
md+='\n\n## History\n\n'+mdtable(history)+'\n\nRule Lab has three observed session dates (9, 12 and 13 October), with configuration/hash tables in the detailed report. This is not ten-session validation. Older ZIP exports do not supply missing completed-bar/continuous-quote histories.\n\n## Unavailable inputs and semantics\n\n'+mdtable(unknowns)
md+='\n\n## Final architecture and freeze\n\n'+fundamental+'\n\n'+mdtable(freeze)+'\n\n'+freeze_note+'\n\n## Council disposition\n\n'+council
md+='\n\n## News review\n\n'+mdtable(news)+'\n\nThe dated news lead supports further filing review; its historical ingestion time is unknown. It cannot establish why the 09:20 VIKRAN call was available, and no score was applied. Search also returned HATHWAYB for HATHWAY and PNC for PNCINFRA: those mismatched entities were rejected.\n\n## Keep / Test / Reject / Required Sample\n\n'+conclusion
md+='\n\n## Detailed artifacts\n\n- EOD_COUNCIL_2026-10-13.html: all 187 calls, ranges, excursions, tightest stop, first +1%, post-milestone result, terminal states, exact families, grades, time buckets and historical Lab cohorts.\n- call_export_endpoint_marks.csv: all 187 calls reconciled to endpoint samples without overwriting frozen exits.\n- all_column_presence.csv: presence audit for every observed normalized field; presence does not certify semantics.\n- ../personal_master_2026-10-13/STRATEGY_RFC.md: full scanner-by-scanner specification.\n- ../personal_master_2026-10-13/rules.json: disabled schema2 implementation contract, not a drop-in for the existing engine.\n- RFC_RATIO_QUANTITY_2026-10-13.md: earlier 12:55 intraday checkpoint retained for provenance, superseded for current counts by this report.\n'
md+='\n## Sources\n\n- https://chartink.com/articles/scanner/trade-and-order-book-data-now-avaliable/ — trade/order and average-quantity meanings.\n- https://chartink.com/articles/scanner/filter-stocks-using-1st-2nd-or-any-candle-in-our-scanner/ — fixed candle offsets.\n- https://www.nseindia.com/static/products-services/indices-impact-cost — liquidity and execution-cost context.\n- Local normalized SQLite audit and supplied CSVs; uploaded HTML generated 17:40:36 IST agrees with the 181 market-hour captures and 15:02:18 market cutoff.\n'
(O/'FINAL_EOD_RFC_2026-10-13.md').write_text(md)
body='<h1>QuantTrade · EOD council</h1><p class="sub">13 October 2026 · database cutoff 15:02:18 IST · exported endpoint 15:29 · gross signal evidence</p>'
body+=p('Decision: no variant is ready for promotion. Establish the completed-bar baseline and reliable lifecycle coverage before the ten-session comparison.')
body+=table(overview)+p(interpretation)
body+='<nav><a href="EOD_COUNCIL_2026-10-13.html">Every call & history</a> <a href="FINAL_EOD_RFC_2026-10-13.md">Full RFC</a> <a href="../personal_master_2026-10-13/STRATEGY_RFC.html">Scanner & column blueprint</a> <a href="../personal_master_2026-10-13/rules.json">Disabled rule contract</a></nav>'
body+=section('Capture coverage',p(coverage)+p(exports)+table(s['gaps']))
body+=section('What worked: recorded positive exits',table(positive))
body+=section('Sampled top ten gainers',p('Day % is the exported day-change field. Call-to-export is an observation; frozen exits stay separate.')+table(gainers))
body+=section('Sampled top ten losers',p('Known index INDIAVIX excluded. No earlier main short call in this sample; exchange/product eligibility still needs verification.')+table(losers))
body+=section('All eight primary shorts',table(shorts))
body+=section('Patterns and failure modes',table(patterns))
body+=section('Parallel Rule Lab',table(todaylab)+p('Full historical session/hash comparisons are in Every call & history. Overlapping variants are not independent trades.')+table(history))
body+=section('Scanner, column and rules freeze',p(fundamental)+table(freeze)+p(freeze_note)+p(council))
body+=section('Missing information',table(unknowns))
body+=section('Dated news lead',table(news)+p('Research lead only; original filing and local availability unverified. No historical score or entry override applied.'))
body+=section('Keep / Test / Reject / Required Sample',p(conclusion))
body+='<p><a href="EOD_COUNCIL_2026-10-13.html#sizing">Open research quantity calculator and detailed evidence</a></p>'
doc='<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>QuantTrade · EOD Review 13 Oct 2026</title><style>body{font:15px/1.55 system-ui;margin:0;background:#071925;color:#e3edf5}main{max-width:1400px;margin:auto;padding:30px}h1,h2{color:#55dfb3}h2{margin-top:38px}.sub{color:#9fb8ca}.scroll{overflow:auto;margin:18px 0}table{border-collapse:collapse;min-width:100%;font-size:13px}td,th{padding:10px;border:1px solid #294454;text-align:left;vertical-align:top}th{background:#123548}tr:nth-child(even){background:#0d2534}a{color:#82d4ff}nav{display:flex;flex-wrap:wrap;gap:20px;padding:18px;background:#102d3d;border-radius:12px}p{max-width:1100px}</style><main>'+body+'</main></html>'
(O/'FINAL_EOD_REVIEW_2026-10-13.html').write_text(doc)
sources_to_hash=[R/'rules.json',R/'ASTRA_PERSONAL_EOD_PROMPT.md',M/'rules.json',M/'STRATEGY_RFC.md']+list(S.glob('*.csv'))+list(S.glob('*.html'))
manifest=dict(session=s['session'],db_market_cutoff=s['last_ist'],generated_at_ist=datetime.now(ZoneInfo('Asia/Kolkata')).isoformat(),active_rules_modified=False,proposal_enabled=False,sources=[dict(path=str(f),sha256=hashlib.sha256(f.read_bytes()).hexdigest(),bytes=f.stat().st_size) for f in sources_to_hash],latest_source_captures=sources)
(O/'REVIEW_MANIFEST.json').write_text(json.dumps(manifest,indent=2))
packet=R/'output/QUANTTRADE_EOD_REVIEW_2026-10-13.zip'
with zipfile.ZipFile(packet,'w',zipfile.ZIP_DEFLATED) as z:
    for folder in (O,M):
        for f in folder.iterdir():
            if f.is_file() and f.suffix in ('.csv','.json','.md','.html'):
                # Preserve old checkpoint outside primary paths but avoid stale old export labels.
                if f.name=='export_top20_1250.csv':continue
                z.write(f,str(f.relative_to(R/'output')))
print(json.dumps(dict(report=str(O/'FINAL_EOD_REVIEW_2026-10-13.html'),packet=str(packet),bytes=packet.stat().st_size,active_rules_hash=manifest['sources'][0]['sha256']),indent=2))
