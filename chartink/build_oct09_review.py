"""Render the reviewed evidence as a reusable decision memo and JSON verdict."""
import csv,json,sqlite3
from pathlib import Path
R=Path(__file__).resolve().parent;O=R/'output/eod_review_2026-10-09';P=R/'output/astra_eod_2026-10-09'
def read(p):return list(csv.DictReader(p.open()))
def table(rows,columns):
    return '\n'.join(['| '+' | '.join(label for key,label in columns)+' |','|'+'|'.join('---' for _ in columns)+'|']+['| '+' | '.join(str(r.get(k,'') if r.get(k,'') is not None else '').replace('|','/') or '—' for k,_ in columns)+' |' for r in rows])
labels=read(O/'top20_detection.csv');stats=read(O/'strategy_statistics.csv');strict=read(O/'strict_calls_corrected.csv');slices=read(O/'hypothesis_slices.csv');tails=read(O/'closed_tails.csv')
main_rows=read(P/'active_rule_lifecycle_calls.csv')
main_lookup={(r['symbol'],r['side']):r for r in main_rows}
for label in labels:
    side='long' if label['label']=='TOP_GAINER_10' else 'short'
    m=main_lookup.get((label['symbol'],side))
    label['main_call_to_eod_pct']=round((1 if side=='long' else -1)*(float(label['eod_price'])/float(m['entry_ltp'])-1)*100,3) if m else ''
    label['main_recorded_return_pct']=m['observed_directional_return_pct'] if m else ''
    label['main_status']=m['terminal_status'] if m else ''
db=sqlite3.connect(f'file:{R/"quanttrade_evidence.sqlite3"}?mode=ro',uri=True)
for r in strict:
    x=db.execute('select payload_json from research_call_events where session_date=? and symbol=? and side=?',('2026-10-09',r['symbol'],r['side'])).fetchone()
    p=json.loads(x[0]);r['families_at_call']=' + '.join(p.get('families',[]));r['grade_at_call']=p.get('grade','unavailable')
    r['entry_range']=r['entry_low']+' - '+r['entry_high']
def n(x):return float(x.replace('₹','').replace(',','').replace('+',''))
portfolio=read(P/'portfolio_holdings.csv');total=sum(n(r['current_value']) for r in portfolio)
for r in portfolio:r['weight_pct']=round(100*n(r['current_value'])/total,2)
portfolio.sort(key=lambda x:x['weight_pct'],reverse=True)
lab=read(P/'rule_lab_calls.csv')
late=sum(t['call_time_ist'][11:16]>='15:30' for t in lab)
news=[dict(symbol=s,event_date='2026-10-09',published_at='2026-10-04 14:57 IST',headline='1:1 bonus issue ex-date',polarity='neutral corporate action',confidence='medium-high; broker calendar, exchange filing not retrieved',expiry='2026-10-10T00:00:00+05:30',use='Historical price-adjustment evidence only; do not treat as bearish sentiment',source_url='https://upstox.com/news/market-news/stocks/dividend-stock-split-bonus-issues-next-week-nmdc-bls-e-services-mold-tek-tech-among-others-in-focus/article-201222/') for s in ['MOLDTECH','MOLDTKPAC']]
(O/'news_evidence.json').write_text(json.dumps(news,indent=2))
memo='''# QuantTrade AI - EOD research review | 9 October 2026

## Decision

No strategy is ready for promotion. Long Breakout's positive gross mean was driven by a few winners; all four closed-result medians were negative. Add three isolated shadow experiments and prioritize source completeness. The evidence supports hypotheses about selection and timing, not an established predictive edge.

This review reconciles the supplied packet with targeted read-only SQLite queries. It records source contradictions explicitly: raw dated entry/exit evidence overrides a derived summary when the summary includes the wrong time window. No orders were placed and no production entry thresholds were changed.

## Coverage and corrections

The packet reports 370 dashboard captures across the full collection day, with median spacing 76 seconds. Collection continued after market close. The important intraday gap was 12:44:34-13:27:13 IST (42.65 minutes). Alert CSVs enumerate 51.26% and 46.70% of declared symbol occurrences. Eleven scanner endpoints contain exactly 50 rows and one 46; this strongly suggests capped exports, but row counts alone cannot prove pagination. These are scanner samples, not a complete NSE ranking.

The Lab began at 13:27:13 IST; its latest new call was at 15:30:49. Its 758 records represent overlapping hypotheses across 577 symbols. There is no morning Lab sample. 446 records were unresolved (58.84%); 441 were flagged stale (58.18%). Closed results are selected by continued quote availability and cannot be extrapolated to all calls.

The packet's main-call excursion calculation continued after exit. Correcting the window reduces MOLDTECH MAE from -9.0208% to -1.3551%. MFE/MAE below use entry through observed exit, or through session end for unresolved calls, include zero at entry, and exclude snapshots with conflicting widget LTPs. They remain lower-resolution observations; missing intervals may conceal extrema and stop crossings. Latest grade/family payloads can change; immutable call payloads are used below where available.

Two raw top losers are contaminated by corporate-action scale changes. A dated broker corporate-action calendar lists MOLDTECH and MOLDTKPAC as ex-1:1-bonus on 9 October. Their -47.50% and -49.88% raw daily changes are excluded from unadjusted bearish-pattern conclusions. Mechanical 1:1 adjustment would imply approximately +5.00% and +0.24% respectively, conditional on a comparable pre-bonus reference; these are diagnostic calculations, not certified exchange returns. Intraday entry-to-exit prices may still be comparable after adjustment, but indicator history needs verification.

Sources: packet capture/alert CSVs; `strict_calls_corrected.csv`; `top20_detection.csv`; [dated corporate-action calendar](https://upstox.com/news/market-news/stocks/dividend-stock-split-bonus-issues-next-week-nmdc-bls-e-services-mold-tek-tech-among-others-in-focus/article-201222/). [Chartink's documentation](https://chartink.com/articles/backtest/backtest-results-faq/) confirms current and mixed-timeframe candle results can repaint. No completed-bar status is available here.

## Immutable main calls (n=4)

There was one positive observed exit, two negative observed exits, and one stale unresolved short. Positive closed fraction = 1/3 (33.33%), not 1/4 realized wins. The long sample is 1/1 closed positive. Shorts are 0/2 closed positive, with one unresolved. These samples do not establish strategy win probabilities.

'''
memo+=table(strict,[('symbol','Symbol'),('side','Side'),('call_time_ist','Call IST'),('entry_range','Fixed range'),('entry_ltp','Call price'),('last_or_exit_ltp','Exit/last'),('observed_directional_return_pct','Return %'),('corrected_mfe_pct','MFE %'),('corrected_mae_pct','MAE %'),('highest_trail','Tightest trail'),('first_protection_time_ist','First +1% IST'),('terminal_status','Status')])
memo+='\n\nSMCGLOBAL used the earlier shadow version, not r2. It reached protection at 10:05:21 IST. The observed exit at 13:27:13 followed the long capture gap: +4.154% is an observed-price result, not proof a stop filled there or at the tighter reference. COCKERILL remains a stale mark, not a closed loss.\n\n'
memo+=table(strict,[('symbol','Symbol'),('rules_version_at_call','Version at call'),('grade_at_call','Grade at call'),('families_at_call','Families at call')])
memo+='\n\n## Experiment comparison\n\n'
memo+=table(stats,[('group','Strategy'),('calls','Calls'),('closed','Closed'),('wins','Positive'),('losses','Negative'),('flat','Flat'),('positive_pct','Positive % of closed'),('mean','Mean %'),('median','Median %'),('unresolved','Unresolved'),('protected','Reached +1%')])
memo+='''

Source: `strategy_statistics.csv`, calculated from packet `rule_lab_calls.csv`. Positive means gross observed exit return above zero. Protection counts include all calls and do not mean booked profit. Overlapping calls must not be combined into a portfolio return.

## Patterns supported by the observations

1. **Winner concentration (n=124 closed Long Breakout).** Mean +0.0323%, median -0.2484%. Removing its best five closed outcomes changes mean to -0.1357% (remaining n=119). The apparent average edge is fragile even before costs. All other strategy means and medians are negative.
2. **Late long entries (n=58 vs 66 closed).** Long Breakout before 14:00 had 24/58 positive (41.38%), mean +0.1312%; at/after 14:00, 19/66 positive (28.79%), mean -0.0547%. Long Continuation before 14:00 had 13/30 positive (43.33%), mean +0.3248%; later, 10/42 (23.81%), mean -0.3382%. This compares only the afternoon observed window. Different holding durations and missing quotes confound causality.
3. **Volume OR bypass.** 142/152 Short Breakdown and 187/197 Short Continuation entries had daily volume ratio below 1.5 or unavailable; the stronger-flow OR branch let them pass. Volume-confirmed Short Breakdown had 4/7 closed positive and mean +0.2491%; the other group had 9/42 and mean -0.3422%. Seven closed outcomes are anecdotal. The same volume gate did not improve longs in today's slice: Long Breakout volume>=1.5 mean -0.1516% (n=23 closed) versus +0.0741% (n=101). Therefore do not apply this filter universally.
4. **Scanner overlap is not additive evidence.** Short Continuation with Exhaustion alone had 5/37 closed positive (13.51%), mean -0.3481%, from 146 calls. Long Breakout with Early Momentum alone had 20/53 (37.74%), mean +0.1249%, from 117 calls. Breakout + Early Momentum produced 0/9 positive closed, but n=9 is anecdotal. Adding scanner names is not demonstrably improving probability.
5. **EOD winner versus successful call differs.** BMWVENTLTD rose another +4.735% from its Lab entry to exported endpoint, but its recorded stop result was -0.5783%. LOTUSCHO had +1.172% favourable short move to endpoint but exited -0.3148%. These are stop-out-then-recovery cases; widening stops is a hypothesis requiring adverse-path/cost testing, not an automatic fix.
6. **Morning discovery existed.** Several eventual gainers were captured by 09:16-09:38. The Lab was installed at 13:27, so its later calls cannot establish that the rule itself delayed morning signals. Source membership at first detection is not an actionable call. Unexpected families at first observation also require widget-label/clock auditing.

Sources: `hypothesis_slices.csv`, packet `rule_lab_scanner_combinations.csv`, and `top20_detection.csv`. Each feature slice uses the row at the recorded Lab entry (758/758 found); no endpoint features are substituted.

## Top 10 exported gainers: detection and calls

Daily % is the exported move versus the source's prior reference. First seen is earliest captured conflict-free scanner row during the session; it may still contain a stale widget and is not an entry recommendation. Call-to-EOD ignores earlier exits and is shown only as a separate trajectory measure. All times IST. Missing call cells mean no same-direction Lab call in this packet.

'''
cols=[('symbol','Symbol'),('eod_change_pct','Daily %'),('first_scanner_time_ist','First scanner IST'),('first_scanner_ltp','First LTP'),('main_call_time_ist','Main call IST'),('lab_call_time_ist','Lab call IST'),('lab_entry','Lab entry'),('call_to_eod_directional_pct','Call→EOD %'),('lab_frozen_result_pct','Recorded exit %')]
memo+=table([r for r in labels if r['label']=='TOP_GAINER_10'],cols)
memo+='\n\n## Top 10 exported losers\n\nMOLDTECH and MOLDTKPAC remain displayed to reconcile the supplied list but are quarantined from raw daily-return conclusions. After excluding them, the supplied top ten contains eight ordinary candidates; a fully adjusted replacement ranking is unavailable.\n\n'
memo+=table([r for r in labels if r['label']=='TOP_LOSER_10'],cols)
memo+='\n\n## Earliest captured context for the top 20\n\n'
memo+=table([r for r in labels if r['main_call_time_ist']],[('symbol','Main card'),('main_call_time_ist','Call IST'),('main_entry','Fixed entry'),('main_call_to_eod_pct','Entry→endpoint %'),('main_recorded_return_pct','Exit/last %'),('main_status','State')])
memo+='\n\nMain-card endpoint return is conditional on holding through the exported endpoint and ignores earlier exits. Exit/last column preserves the recorded main outcome. Legacy cards lack complete immutable call-feature history.\n\n'
memo+=table(labels,[('symbol','Symbol'),('first_scanner_time_ist','First seen IST'),('first_scanner_families','Captured families')])
memo+='''

Main lifecycle contained same-direction calls for TARAPUR, BMWVENTLTD and RSYSTEMS among the exported gainers (3/10), and MOLDTECH among raw losers (1/10, corporate-action contaminated). The Lab's same-direction union detected BMWVENTLTD, RSYSTEMS and ADSL (3/10 gainers), LOTUSCHO and HCG (2/10 raw losers; 2/8 after excluding the two bonus rows). This is sampled-list recall, not NSE-wide recall or a win rate. Exact per-strategy overlap differs; see the packet strategy summary.

## Closed tails: five best and five worst per strategy

'''
memo+=table(tails,[('strategy','Strategy'),('rank_group','Tail'),('symbol','Symbol'),('call_time_ist','Call IST'),('entry','Entry'),('closed_result_pct','Exit %'),('mfe_pct','MFE %'),('mae_pct','MAE %')])
memo+='''

## Failure attribution

Observable categories overlap and must not be summed: 446/758 unresolved; 441/758 explicitly stale; 758/758 have no per-widget completed-bar certification; 2/20 raw endpoint labels have bonus-event contamination; 2 identified endpoint recoveries after negative Lab stops (BMWVENTLTD and LOTUSCHO). The 312 closed experimental outcomes include 208 negative, 93 positive and 11 flat.

Late extension, false structure, weak liquidity, higher-timeframe conflict and unsuitable stop anchoring cannot yet receive causal failure counts. They require complete quote paths, rule evaluations and comparable controls. Entry features and source combinations support the hypotheses above but do not prove the cause of an individual loss. The 42.65-minute collector gap affected the main morning lifecycle; the Lab began at its end.

'''
memo+=f'An additional engine edge case admitted {late} new Lab hypotheses during the 15:30 minute. They must be treated as end-of-session admissions with insufficient follow-up, not comparable full-duration calls. A later engineering correction should cut new admissions before close while continuing monitoring.\n\n'
memo+='## Portfolio context\n\n'
memo+=table(portfolio,[('symbol','Holding'),('current_value','Observed value'),('weight_pct','Weight %'),('overall_pnl','Overall P&L'),('today_pnl','Today P&L')])
memo+=f'\n\nTop three holdings account for {sum(x["weight_pct"] for x in portfolio[:3]):.2f}% of observed current value (n=9 holdings). Today +INR 36,741.15 does not erase overall -INR 16,03,741.32. GOLKUNDIA contributed the largest positive daily amount; GSPLTRANS the largest negative. The stored portfolio actions report no current deterministic rule evidence; no holding exit is inferred from absent scanner membership. Source: packet portfolio files.\n\n'
changes=[]
for name in ['long_break_before1400','long_trend_before1400','short_break_volume']:
    c=json.loads((R/'rule_lab'/f'rules_{name}.json').read_text());changes.append(dict(id=c['id'],file=f'rule_lab/rules_{name}.json',status='enabled shadow experiment',extra_and=c['entry']['all'][-1],version=c['version']))
verdict=dict(session='2026-10-09',production_promotion=False,strategies={s['group']:'unvalidated; retain baseline for controlled comparison' for s in stats},failure_counts=dict(closed_negative=208,closed_positive=93,closed_flat=11,unresolved=446,stale=441,raw_corporate_action_labels=2,categories_overlap=True),proposed_rule_patches=changes,minimum_sessions=10,walk_forward_sessions=18)
(O/'verdict.json').write_text(json.dumps(verdict,indent=2))
memo+='''## Implemented research updates

Three new JSON configurations appear as separate Rule Lab tabs on the next engine refresh. Each preserves its baseline conditions and adds exactly one test condition. They start with new configuration hashes and fresh forward calls. Exit monitoring continues after the entry cutoff.

- Long Breakout - Before 14:00: baseline AND entry_minutes_ist < 840.
- Long Continuation - Before 14:00: baseline AND entry_minutes_ist < 840.
- Short Breakdown - Volume Confirmed: baseline AND daily volume/SMA20 >= 1.5. The flow OR branch can no longer substitute for this required volume condition.

Required columns are unchanged, with capture time providing IST entry minutes. These experiments do not implement a daily five-card admission cap; they preserve discovery for comparison. A monitor shortlist must be a separately tested selection policy, not arbitrary first-five or retrospective winners. No validated profitability claim is attached to the new tabs.

Reject a proposed improvement if matched-session net expectancy fails to improve, gains disappear after costs, or quote coverage/sample composition drives the result. Freeze definitions before collection. Require at least 10 comparable sessions, per-arm sample counts and uncertainty, then 18-session walk-forward evidence before automated execution discussion. These minimums alone do not establish statistical validity.

## KEEP / TEST / REJECT / REQUIRED DATA / NEXT SESSION

KEEP: immutable entry, independent strategy histories, persisted stop chronology, all cards retained, protection flag separate from exit P&L.

TEST: the three isolated conditions above. A later completed-bar test can follow only when completion fields are captured.

REJECT: direct one-day promotion, summing overlapping calls as portfolio return, raw bonus-day loser labels, replacing negative stopped results with positive endpoint returns, adding all scanner votes as if independent.

REQUIRED DATA: continuing quotes for all called symbols even after scanner disappearance; widget timestamps; bar completion; corporate-action adjusted history; complete scanner membership; spread/cost estimates; immutable feature/grade payloads at call. No broad news sentiment score is inferred; dated bonus evidence is saved in news_evidence.json with confidence and expiry.

NEXT SESSION: run the existing four baselines and three new research tabs on the same captures. Check missing-quote counts before comparing returns. Produce paired daily comparisons and a small monitorable shortlist only under a predefined selection rule. The calendar day after Friday is not assumed to be a trading session.

## Machine-readable verdict

```json
'''+json.dumps(verdict,indent=2)+'\n```\n'
(O/'EOD_REVIEW_2026-10-09.md').write_text(memo)
print(O/'EOD_REVIEW_2026-10-09.md')
