"""Build an isolated council handoff; never changes the active rule configuration."""
import csv
import hashlib
import html
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'output/council_2026-10-09'
AUDIT = ROOT / 'output/eod_review_2026-10-09'
PACK = ROOT / 'output/astra_eod_2026-10-09'

RFC = '''# RFC 2026-10-09 — Personal Diamond selection council

## Decision
Do not promote a new trading rule today. Preserve the current personal configuration while testing three isolated hypotheses. None is a proven best rule. The current personal-selective v2 has no forward-call evidence in this sample. A shortlist of up to three longs and two shorts is a workload limit, not a promise of five opportunities or profitable trades. Zero eligible calls is valid. No orders or active rule changes were made by this review.

## Corrected evidence boundary
The DB contains three intraday capture dates, but only ONE Rule Lab session and four immutable research calls on 9 October. Historical snapshots are not historical results for today's rules. During 09:15 <= IST < 15:30, dashboard captures were 309 on 7 October, 53 on 8 October and 268 on 9 October. Maximum gaps were 114 seconds, 129.05 minutes and 42.65 minutes respectively. On 9 October the material gap was 12:44:34–13:27:13. The earlier packet's 370 captures used a different, full-collection window; do not mix these denominators.

The generated EOD HTML incorrectly counts all capture sources as dashboard coverage and mixes overnight gaps into the session audit. Its lifecycle since-call field is absent from all 1,523 persisted lifecycle payloads. Its top lists rank repeated strategy returns, not unique stocks' daily changes. Therefore this council uses the earlier corrected row audit plus targeted read-only SQLite verification, not those HTML headings as ground truth.

Alert exports enumerate only 51.26% and 46.70% of declared symbol occurrences. Endpoints contain 50 rows per scanner, except weekly bull with 46; they are not complete NSE rankings. Intraday [0] candles may still be forming. Per-widget completion timestamps, reliable continuous quotes after scanner disappearance, spreads/depth, actual fills/costs, and certified corporate-action adjustments are unavailable. Missing evidence must remain UNKNOWN.

## Council findings and RFC priorities
Data auditor — BLOCK promotion: recompute signed return from immutable entry and valid observation. Keep observed exit, last mark and MFE separate. Restrict coverage by source and explicit IST session boundaries. Show actual session counts and unresolved denominators.

Engine auditor — BLOCK version pooling: SMCGLOBAL's immutable entry is shadow-2026-10-09, but its latest payload says shadow-2026-10-09-r2. Persist entry_rule_version independently of monitoring_rule_version. The session/side/symbol lifecycle key does not isolate strategy versions. Do not relabel old entries when deploying a new rule.

Risk reviewer — FIX lifecycle consistency: Short Exit alone rejects a new short, but the retained-call path still needs two opposing families for exit review. A valid hard-veto event should produce explicit EXIT REVIEW, not merely WATCH. A review signal is not a filled exit. Staleness alone is not a price reversal.

Quant reviewer — TEST, not endorse: all four experiment medians are negative. There are 758 overlapping trials across 577 symbols; 312 closed, 446 unresolved, 441 stale. Closed-only rates have selection bias. More scanner names are correlated features, not independent votes. Four core groups are not four independent confirmations; one uses pending order quantities and participation can be redundant with mandatory executed-flow gating.

Personal trader reviewer — prioritize reliable, timely evidence rather than a daily trade quota. Keep fixed call time/range, last quote age, monotonic trail and first protection event visible. The header's quality gate and Active Gem lifecycle eligibility are different; use one documented eligibility definition before treating a diamond badge as consistent.

## Three exact, inactive proposals
The attached JSON files are disabled copies of the three existing post-EOD Lab hypotheses, with new proposal identities. They are outside the auto-loaded rule_lab directory. They are NOT additional proven strategies and have no forward results of their own. Baseline slices below motivated them after observing the same session; they are in-sample, not validation.

1. TEST — Diamond Breakout / early afternoon. All long structure, momentum, executed-flow, turnover and stop gates AND LTP > previous 15m high AND entry time <14:00 IST. Participation remains (daily volume ratio >=1.5 OR 5m executed buy/sell ratio >=2), while executed ratio >=1.3 is independently mandatory. Baseline pre-14 slice: 119 calls, 58 closed, 24 positive (41.38%), mean +0.1312%, median -0.1710%. Later slice: 66 closed, 28.79% positive, mean -0.0547%. Removing five best early exits makes mean -0.1482%. Failure risks: forming-bar false breakout, late deployment, missing quotes, trading costs and time-to-close confounding. This is NOT evidence for the unobserved morning.

2. TEST — Diamond Continuation / early afternoon. Same common long gates AND LTP >15m EMA AND daily EMA20 >EMA50 AND entry time <14:00 IST. Baseline pre-14 slice: 49 calls, 30 closed, 13 positive (43.33%), mean +0.3248%, median -0.1201%. Later: 42 closed, 23.81% positive, mean -0.3382%. Removing the best five early exits makes mean -0.1766%. Failure risks: correlated breakout entries, chasing extension, winner concentration and overnight fundamental assumptions. Do not OR this into the personal rule until compared independently.

3. TEST — Diamond Breakdown / volume confirmed. Existing bearish structure/momentum/flow/risk/breakdown gates AND daily volume ratio >=1.5; the strong-flow OR must not bypass this extra volume requirement. Baseline slice: 10 calls, seven closed, four positive (57.14%), mean +0.2491%, median +0.0870%; other 42 closed: 21.43% positive, mean -0.3422%. Seven is far too small. Mandatory volume did NOT improve the long breakout slice (23 closed mean -0.1516% versus 101 closed +0.0741%), so do not apply it universally. Earlier shorts performed worse than later shorts; do not claim a universal early-entry advantage.

Required fields and exact AND/OR expressions are enumerated in each JSON. Long common gates require LTP above daily VWAP, 15m VWAP and 15m Supertrend; bullish 5m candle and 1m opening comparison; numeric executed quantities and ratio; turnover proxy >=1 crore; stop distance >0 and <=2%. The short proposal uses its exact reverse conditions in JSON. Turnover proxy is NOT spread/liquidity assurance. The existing Lab uses directional 15m VWAP trailing; personal short stop logic differs, so their returns are not interchangeable.

The Lab schema does not implement the personal daily shortlist budget, completed-candle validation or corporate-action quarantine. These proposals alone must not be presented as implementing those controls. Their enabled flag remains false; activating a proposal requires explicit approval and engine compatibility checks. Preserve the existing Lab baseline for comparison.

## Performance interpretation
Four immutable calls: one positive observed exit, two negative observed exits, one unresolved. Closed positive fraction 1/3 =33.33%; longs 1/1 and shorts 0/2, with one stale short. This is not a reliable win probability. SMCGLOBAL reached +1% at 10:05:21 IST and later showed +4.154% at observed exit following the capture gap; neither the stop price nor observed price proves a fill. Its grade-1 entry family combination was Early Momentum + Breakout + Swing Accumulation (not its later family set). MOLDTECH is quarantined for corporate-action contamination; do not use its large daily drop as bearish evidence. No grade-3 immutable call exists in this sample. Legacy retained cards are a separate cohort, not additional validated calls.

All returns are gross observed-price outcomes. Sum of since-call percentages is a sum of percentage points, NOT a portfolio return. No actual net P&L or guarantee of 2% daily profit is supported. A +1% observed MFE is 'profit-protection reached', not booked profit; gaps can hide both extrema and stop crossings.

## Independent market research and data additions
Chartink documents repainting for current/mixed-timeframe backtests: https://chartink.com/articles/backtest/backtest-results-faq/ . Store candle start/end, completion flag, widget source timestamp and receipt timestamp. Do not rebuild historical decisions using today's completed daily values.

NSE explains size-dependent impact cost: https://www.nseindia.com/static/products-services/indices-impact-cost . Add best bid/ask, spread and executable depth/impact estimate where licensed data permits. Cumulative daily volume times LTP is only a coarse filter, not an institution-grade execution model.

The primary US-equity opening-range research by Zarattini, Barbon and Aziz is a research lead, not NSE validation: https://papers.ssrn.com/sol3/papers.cfm?abstract_id=4729284 . Same-time relative volume and a completed opening range would require historical intraday volume baselines and completed bars absent here. Do not import published profitability or optimize extra thresholds from today's winners.

Add corporate-action flags and adjusted historical references, stable instrument IDs, an independent continuing quote subscription for every admitted call, and an append-only rule/entry/stop/exit event ledger. Fundamentals need publication timestamps: EPS, ROCE and leverage may help a separate multi-day quality review, not an automatic intraday veto or signal override. The sector-relative formula remains unresolved and is excluded.

News evidence: a broker calendar updated 4 October 2026, 14:57 IST lists 1:1 bonuses for MOLDTECH and MOLDTKPAC with 9 October ex-date. Source: https://upstox.com/news/market-news/stocks/dividend-stock-split-bonus-issues-next-week-nmdc-bls-e-services-mold-tek-tech-among-others-in-focus/article-201222/ . Symbols matched; polarity neutral/mechanical; confidence medium until exchange verification; sentiment relevance expires 10 October 00:00 IST, but the historical corporate-action flag must remain. No other causal headline attribution is asserted. Market regime is context, not a technical override.

## Intraday to multi-day boundary
Keep intraday exits and multi-day admission separate. Do not convert a stopped or losing intraday position into an investment. A multi-day candidate requires independently tested daily/weekly structure, point-in-time fundamentals, adjusted prices, overnight gap-risk budget and delivery eligibility. No multi-day edge has been established by these intraday data. Overnight cash shorts must not be assumed available.

## Keep / Test / Reject / Required Sample
KEEP: immutable entries; monotonic trail; +1% protection label; missing-input rejection; quote conflict veto; hard scanner conflicts; research-visible history; small personal cap; versioned baseline.
TEST: only the three isolated proposals above, on the same future quotes and common exit assumptions. Report exact family combination, grade, side, entry time, version and unique-symbol/session counts, including unresolved cases.
REJECT: guaranteed daily profit/no loss; forced five trades; a score as probability; endpoint winners as proof of early tradability; post-exit MFE credited to the trade; overlapping calls summed as portfolio return; stale marks called wins; one-day winner-rule unions; production promotion now.
REQUIRED SAMPLE: at least 10 comparable prospective sessions before production review and at least 18-session walk-forward evidence before any automated execution discussion. Session count alone is insufficient: require broad quote coverage, enough independent outcomes in each side/setup, positive net expectancy under declared cost scenarios, tolerable drawdown, uncertainty intervals and robustness without best-five winners. Register thresholds before testing; do not repeatedly tune the holdout. Keep unresolved denominators visible rather than silently excluding failures.

## Next-session checklist
Confirm capture/quote clocks and market status; preserve rule hashes; do not reset existing call identities. Verify stale, conflict, missing-field, short-cover veto and overnight rejection paths. Collect continuous quotes after symbols disappear. Run the same baseline and approved experiments concurrently without changing thresholds midday. At EOD regenerate source-specific coverage, immutable call/exit tables and cost-labelled comparison. Review discrepancies before promoting any rule. The Analysis generator's identified defects remain open; this RFC does not silently patch it.
'''

def rows(path):
    with path.open(newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))

def table(items):
    if not items:
        return '<p>No observations.</p>'
    keys=list(items[0])
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+html.escape(k)+'</th>' for k in keys)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+html.escape(str(r.get(k,'')))+'</td>' for k in keys)+'</tr>' for r in items)+'</tbody></table></div>'

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT/'proposals').mkdir(exist_ok=True)
    db=sqlite3.connect(f'file:{ROOT / "quanttrade_evidence.sqlite3"}?mode=ro',uri=True)
    immutable={r[0]:json.loads(r[1]) for r in db.execute('select symbol,payload_json from research_call_events where session_date=?',('2026-10-09',))}
    strict=rows(AUDIT/'strict_calls_corrected.csv')
    for r in strict:
        r['families']= ' + '.join(immutable[r['symbol']].get('families', []))
        r['observed_mae_pct']=r['corrected_mae_pct']
        r['observed_mfe_pct']=r['corrected_mfe_pct']
    with (OUT/'immutable_calls.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(strict[0]));w.writeheader();w.writerows(strict)
    proposals=[]
    for stem in ['rules_long_break_before1400','rules_long_trend_before1400','rules_short_break_volume']:
        cfg=json.loads((ROOT/'rule_lab'/f'{stem}.json').read_text())
        cfg.update(id='council_'+cfg['id'],version='council-2026-10-09-proposal-v1',enabled=False)
        cfg['notes'].append('Inactive RFC copy outside auto-loaded rule_lab directory; no forward results belong to this proposal.')
        dest=OUT/'proposals'/f'{stem}.json'
        dest.write_text(json.dumps(cfg,indent=2)+'\n')
        proposals.append(cfg)
    (OUT/'RFC_PERSONAL_DIAMOND.md').write_text(RFC)
    sections=[]
    for para in RFC.split('\n\n'):
        if para.startswith('## '): sections.append('<h2>'+html.escape(para[3:])+'</h2>')
        elif para.startswith('# '): sections.append('<h1>'+html.escape(para[2:])+'</h1>')
        else: sections.append('<p>'+html.escape(para)+'</p>')
    datasets=[('Immutable calls (n=4)',strict),('Baseline strategies',rows(AUDIT/'strategy_statistics.csv')),('In-sample hypothesis slices',rows(AUDIT/'hypothesis_slices.csv')),('Exact scanner-family combinations — baseline',rows(PACK/'rule_lab_scanner_combinations.csv')),('Top 20 exported outcomes — not complete NSE',rows(AUDIT/'top20_detection.csv')),('All 758 baseline Lab calls — separate from immutable personal calls',rows(PACK/'rule_lab_calls.csv'))]
    for title,data in datasets:
        sections.append('<details><summary>'+html.escape(title)+'</summary>'+table(data)+'</details>')
    sections.append('<h2>Exact inactive proposals</h2>'+''.join('<pre>'+html.escape(json.dumps(c,indent=2))+'</pre>' for c in proposals))
    page='<!doctype html><html lang="en"><meta charset="utf-8"><title>QuantTrade Personal Diamond Council · 9 October 2026</title><style>body{font:16px system-ui;line-height:1.6;max-width:1150px;margin:32px auto;padding:0 24px;color:#173043;background:#f7fafc}h1,h2{color:#075d68}p{white-space:pre-line}table{border-collapse:collapse;font-size:12px}td,th{border:1px solid #b9cbd5;padding:7px;vertical-align:top}th{background:#e2eff3}.scroll{overflow:auto;max-height:700px}details{padding:15px;margin:12px 0;background:white;border:1px solid #c7d8e0}summary{cursor:pointer;font-weight:bold}pre{white-space:pre-wrap;background:#eaf0f4;padding:18px}@media print{.scroll{max-height:none;overflow:visible}body{max-width:none}}</style><body>'+''.join(sections)+'</body></html>'
    (OUT/'COUNCIL_REPORT.html').write_text(page)
    sources=[ROOT/'rules.json',ROOT/'rules_shadow_2026-10-09.json',AUDIT/'strict_calls_corrected.csv',AUDIT/'top20_detection.csv',PACK/'rule_lab_calls.csv']
    (OUT/'provenance.json').write_text(json.dumps({'session':'2026-10-09','scope':'Prior corrected audit artifacts plus read-only DB verification; no active changes','lab_sessions':[r[0] for r in db.execute('select distinct session from lab_trials')],'immutable_call_count':len(immutable),'sources':{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}},indent=2))
    db.close()
    print(OUT/'COUNCIL_REPORT.html')

if __name__=='__main__': main()
