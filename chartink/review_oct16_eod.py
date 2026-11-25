"""Read-only October 16 reconciliation. Never feeds or modifies the trading engine."""
import collections
import csv
import hashlib
import html
import json
import statistics
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'output/eod_review_2026-10-16'
EXPORTS = Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-16_with updated scanner filter ')
IST = ZoneInfo('Asia/Kolkata')
DAY = '2026-10-16'
CA_URL = 'https://nsearchives.nseindia.com/corporate/BANSALWIRE_24092026172548_Intimation_of_Record_date.pdf'


def num(x):
    try:
        v = float(str(x).replace(',', ''))
        return v if abs(v) < float('inf') else None
    except (ValueError, TypeError):
        return None


def local(t):
    return datetime.fromisoformat(t).astimezone(IST).strftime('%H:%M:%S') if t else 'UNKNOWN'


def read_csv(p):
    with p.open(encoding='utf-8-sig', newline='') as f:
        return [{k.lower().strip(): v for k, v in r.items()} for r in csv.DictReader(f)]


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def table(rows, fields):
    if not rows:
        return '<p>Not available.</p>'
    def value(v):
        if v is None:
            return 'UNKNOWN'
        if isinstance(v, float):
            return f'{v:,.4f}'
        if isinstance(v, (list, dict)):
            return json.dumps(v, ensure_ascii=False)
        return str(v)
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+html.escape(label)+'</th>' for key,label in fields)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+html.escape(value(r.get(key)))+'</td>' for key,label in fields)+'</tr>' for r in rows)+'</tbody></table></div>'


def main():
    base = json.loads((OUT/'evidence.json').read_text())
    hashes = {p.name: sha(p) for p in (ROOT/'rules.json', ROOT/'rules_shadow.json', ROOT/'rules_shadow_2026-10-09.json')}
    db = sqlite3.connect(f'file:{ROOT / "quanttrade_evidence.sqlite3"}?mode=ro', uri=True)
    db.execute('PRAGMA query_only=ON')
    db.execute('BEGIN')
    calls = [json.loads(r[0]) for r in db.execute('SELECT payload FROM architecture_calls WHERE session=?', (DAY,))]
    configs = {h: json.loads(raw) for h,raw in db.execute('SELECT hash,config_json FROM architecture_configs')}
    summary = json.loads((ROOT/'output/eod_2026-10-16/simulation_summary.json').read_text())
    pdb = sqlite3.connect(f'file:{ROOT / "quanttrade_positions.sqlite3"}?mode=ro', uri=True)
    pdb.execute('PRAGMA query_only=ON')
    pdb.execute('BEGIN')
    papers = [json.loads(r[0]) for r in pdb.execute('SELECT payload FROM paper_calls')]
    papers = [p for p in papers if p.get('session_date') == DAY]
    endpoints = collections.defaultdict(set)
    for p in EXPORTS.glob('*.csv'):
        if 'alert_triggers' in p.name:
            continue
        for r in read_csv(p):
            q = num(r.get('ltp'))
            if q and r.get('symbol'):
                endpoints[r['symbol']].add(q)
    endpoints = {s: next(iter(v)) for s,v in endpoints.items() if len(v)==1}
    paper_rows = []
    for p in papers:
        entry, qty = num(p.get('entry_price')), num(p.get('quantity'))
        sign = 1 if p.get('side') == 'long' else -1
        closed = bool(p.get('return_frozen'))
        exit_q = num(p.get('exit_price')) if closed else None
        endpoint = endpoints.get(p['symbol'])
        last = num(p.get('ltp'))
        q = exit_q if closed else last
        notional = entry*qty if entry and qty is not None else None
        pnl = sign*(q-entry)*qty if q is not None and notional is not None else None
        r = dict(id=p['id'], version=p['rules_version'], symbol=p['symbol'], side=p['side'], entry_ist=local(p.get('entry_time')),
                 entry=entry, quantity=qty, entry_value=notional, closed=closed, frozen_exit=exit_q,
                 exit_ist=local(p.get('exit_time')), exit_reason=p.get('exit_reason'), last_ltp=last,
                 last_quote_ist=local(p.get('quote_time') or p.get('last_observed_capture')),
                 last_known_pnl=pnl, last_known_return_pct=100*pnl/notional if notional else None,
                 export_ltp=endpoint, export_hold_return_pct=sign*(endpoint/entry-1)*100 if endpoint and entry else None,
                 post_exit_export_pct=sign*(endpoint/exit_q-1)*100 if endpoint and exit_q else None,
                 export_open_valuation_pnl=sign*(endpoint-entry)*qty if not closed and endpoint and entry and qty is not None else None)
        paper_rows.append(r)
    strategy = []
    for saved in summary['strategies']:
        rows = [p for p in paper_rows if p['version']==saved['rules_version']]
        d = sum(p['entry_value'] for p in rows if p['entry_value'] is not None)
        booked = sum(p['last_known_pnl'] for p in rows if p['closed'] and p['last_known_pnl'] is not None)
        open_pnl = sum(p['last_known_pnl'] for p in rows if not p['closed'] and p['last_known_pnl'] is not None)
        assert len(rows)==saved['calls']
        assert abs(d-saved['total_entry_notional']) < .02
        assert abs(booked-saved['booked_pnl']) < .02
        assert abs(open_pnl-saved['open_pnl']) < .02
        covered = [p for p in rows if not p['closed'] and p['export_open_valuation_pnl'] is not None]
        opens = [p for p in rows if not p['closed']]
        covered_notional = sum(p['entry_value'] for p in covered)
        study_pnl = sum(p['export_open_valuation_pnl'] for p in covered)
        strategy.append(dict(version=saved['rules_version'], calls=len(rows), long=sum(p['side']=='long' for p in rows), short=sum(p['side']=='short' for p in rows),
            entry_value=d, booked_pnl=booked, open_last_known_pnl=open_pnl, overall_last_known_pct=(booked+open_pnl)/d*100,
            booked_contribution_pct=booked/d*100, open_contribution_pct=open_pnl/d*100,
            closed=sum(p['closed'] for p in rows), wins=sum(p['closed'] and p['last_known_pnl']>0 for p in rows), losses=sum(p['closed'] and p['last_known_pnl']<0 for p in rows), flats=sum(p['closed'] and p['last_known_pnl']==0 for p in rows),
            unresolved=len(opens), cache_stale_count=saved['stale_valuations'], eod_stale_open=len(opens), saved_coverage_pct=saved['coverage_pct'],
            export_matched_open=len(covered), export_unmatched_open=len(opens)-len(covered), export_matched_open_notional=covered_notional,
            export_subset_hold_pnl=study_pnl, export_subset_hold_pct=study_pnl/covered_notional*100 if covered_notional else None,
            config_hashes=sorted({c['config_hash'] for c in calls if c['rules_version']==saved['rules_version']}),
            first_entry_ist=local(saved['first_entry']), last_entry_ist=local(saved['last_entry'])))
    movers = base['outcome_labels']
    mover_keys = {(r['side'], r['symbol']) for r in movers}
    funnels = collections.defaultdict(lambda:dict(rows=0, blockers=collections.Counter(), confirmed_rows=0, before0930_rows=0, before0930_blockers=collections.Counter()))
    missed = collections.defaultdict(lambda:dict(rows=0, blockers=collections.Counter(), first_confirmed=None))
    from evidence_budget import assert_poll_complete,session_of  # counts rows as polls: refuse deduplicated sessions
    assert_poll_complete(db,'admission_funnel','0000-00-00')  # this read has no date range
    for obs,h,side,sym,raw,detail in db.execute('SELECT observed,hash,side,symbol,blockers_json,detail_json FROM admission_funnel ORDER BY observed'):
        blockers = json.loads(raw)
        f = funnels[h]; f['rows'] += 1; f['blockers'].update(blockers)
        f['confirmed_rows'] += 'NOT_CONFIRMED' not in blockers and 'UNIVERSE_EXCLUDED' not in blockers
        if local(obs) < '09:30:00':
            f['before0930_rows'] += 1; f['before0930_blockers'].update(blockers)
        if (side,sym) in mover_keys:
            m = missed[(h,side,sym)]; m['rows'] += 1; m['blockers'].update(blockers)
            if 'NOT_CONFIRMED' not in blockers and 'UNIVERSE_EXCLUDED' not in blockers and m['first_confirmed'] is None:
                m['first_confirmed'] = dict(time_ist=local(obs), blockers=blockers, details=json.loads(detail))
    for m in movers:
        m['audit_by_version'] = {configs[h]['version']:missed[(h,m['side'],m['symbol'])] for h in configs}
        if m['symbol']=='BANSALWIRE':
            m['quarantine']='EXCLUDED FROM PERFORMANCE RANKING: 5-for-1 subdivision, record date 2026-10-16. Raw -80.53% is unadjusted and not a short profit.'
            m['corporate_action_source']=CA_URL
            m['illustrative_split_adjusted_change_pct']=((1+m['session_change_pct']/100)*5-1)*100
    extra_loser = sorted(read_csv(EXPORTS/'🔻 TOP LOSER DETECTOR.csv'),key=lambda r:num(r.get('% change')) or 0)[10]
    entry_diagnostics = []
    for h,cfg in configs.items():
        cs=[c for c in calls if c['config_hash']==h]
        neither = []; opposing_st = []
        for c in cs:
            g=c.get('assessment',{}).get('groups',{})
            if g.get('MOMENTUM')!='PASS' and g.get('FLOW')!='PASS':neither.append(c['symbol'])
            r=c.get('entry_technical',{});q=num(c['entry_ltp']);st=num(r.get('15m supertrend(7,3)'))
            if st and (1 if c['side']=='long' else -1)*(q-st)<=0:opposing_st.append(c['symbol'])
        entry_diagnostics.append(dict(version=cfg['version'],n=len(cs),momentum_and_order_share_both_not_pass=len(neither),symbols_neither=neither,
            entry_against_15m_supertrend=len(opposing_st),symbols_opposing_supertrend=opposing_st,
            catalysts_unknown=sum(c.get('layers',{}).get('catalyst',{}).get('status')=='UNKNOWN' for c in cs),
            entry_score_counts=dict(collections.Counter(c.get('rank_score') for c in cs)),
            first_call_ist=min(local(c['entry_time']) for c in cs)))
    column_consistency=collections.Counter()
    for raw, in db.execute('SELECT columns_json FROM dashboard_row_history WHERE captured_at_utc>=? AND captured_at_utc<=?',('2026-10-16T03:45:00+00:00','2026-10-16T10:00:00+00:00')):
        row={k.lower():v for k,v in json.loads(raw).items()}
        column_consistency['rows']+=1
        column_consistency['daily_vwap_equals_15m_vwap']+=row.get('vwap')==row.get('15m vwap')
        column_consistency['ltp_equals_5m_close']+=row.get('ltp')==row.get('5m close')
    learned=db.execute('SELECT count(*),count(distinct session) FROM learned_call_outcomes').fetchone()
    historical_sessions=db.execute('SELECT session,count(*) FROM lab_trials GROUP BY session').fetchall()
    endpoint_research=[]
    for c in base['call_details']:
        endpoint_research.append(dict(c))
    proposals = dict(status='NOT ACTIVATED',base_version=base['active_version'],minimum_comparable_sessions=10,minimum_walkforward_sessions=18,
        hypotheses=[
            dict(id='OCT16-H1',decision='TEST',side='both',horizon='intraday',n=119,
                 conditions={'AND':['verified_same_bucket_discovery','directional_daily_VWAP','directional_15m_VWAP_only_at_or_after_09:30',{'AT_LEAST_2_OF':['MOMENTUM_PASS','ORDER_SHARE_60_PERCENT_PASS','PARTICIPATION_PASS']} ]},
                 required_columns=['ltp','vwap','15m vwap','5m open','5m close','1m open','1m buy orders quantity','1m sell order quantity','5m buy/sell qty ratio'],
                 rationale='Test reverting mandatory ratio + mandatory scanner participation to the user-agreed two-of-three confirmation. Existing 119 calls are not a counterfactual sample for this change.',
                 failure_mode='More false positives and correlated scanner participation. Freeze all other settings; replay losers and non-movers too; no threshold optimization.'),
            dict(id='OCT16-H2',decision='TEST',side='both',horizon='intraday',n=119,
                 conditions={'AND':['HISTORICAL_LIQUIDITY_PASS',{'OR':['20d_average_volume_x_prior_adjusted_close_above_predeclared_turnover_floor','validated_time_of_day_relative_volume_pass']},'spread_and_circuit_eligibility_known','unchanged_entry_safety']},
                 required_columns=['point-in-time prior adjusted close','20d average volume','time-normalized intraday volume history','spread','price bands'],
                 rationale='Cumulative volume / turnover at 09:20 is a different quantity from full-day liquidity. Test historical liquidity instead of simply removing liquidity protection.',
                 failure_mode='Smallcap/circuit-limited and wide-spread entries; historical averages may be distorted by corporate actions. Additional inputs required.'),
            dict(id='OCT16-H3',decision='KEEP',side='both',horizon='intraday lifecycle',n=111,
                 conditions={'AND':['post_entry_directional_exit_alert_seen','fresh_nonconflicting_quote_at_or_after_alert_capture','freeze_first_exit_once']},
                 unavailable_action='EXIT_PENDING_QUOTE; never book at an old LTP',
                 required_columns=['alert trigger time','first capture time','quote exchange/source time','price','stable instrument identifier'],
                 rationale='111 architecture calls remain open after the last capture. Continuous quotes and quote-backed exits are prerequisites to learning stop/target behaviour.',
                 failure_mode='Exit priority currently runs advance(stop/target/widget warning) before a newly discovered explicit alert; earliest event ordering remains unproven.')])
    findings = [
        'No EOD return or reliable win rate is established. Live dashboard capture stops at 12:19:31 IST, leaving 190 minutes 29 seconds to the regular close without a dashboard capture. The simulation JSON last valuation is 12:18.',
        'A report generated at 17:23 is not evidence captured at 17:23. The uploaded EOD, Rule Lab and Pattern Learning HTML all reuse the morning/noon ledger.',
        'Main V20.0: 56 calls (50 long, 6 short), 4 closed (1 positive, 2 negative, 1 flat), 52 unresolved. Shadow V20.1: 63 calls (58 long, 5 short), 4 closed (1 positive, 2 negative, 1 flat), 59 unresolved. Duplicate/overlapping symbols across variants are not independent trades.',
        'Neither engine is a curated 0–5-call strategy: max_daily_candidates is null, and maximum_display_candidates=5 is only a presentation setting. Missing a top gainer does not prove that increasing calls improves expectancy.',
        '15m structure is NOT used before 09:30 in the stored evaluations. No morning call can be blamed on that gate alone. All 180 early assessments passing the older two-of-three diagnostic had unknown alert coverage; current V20 strict confirmation is different.',
        f"Column redundancy: all {column_consistency['rows']:,} session dashboard rows have identical daily VWAP and 15m VWAP values, and identical LTP and current 5m Close values. These are not independent confirmations. The latter is consistent with forming/current bars; a clock/completion flag is still required to prove candle timing.",
        'Actual strict_layers code uses Structure AND executed 5m ratio AND scanner participation. It ignores Momentum and 60% received-order share as mandatory confirmation, and removes 15m Supertrend from mandatory late structure. JSON late_structure and lifecycle descriptions still describe older behaviour.',
        'Volume Blast is direction-neutral and shares volume logic with Breakout. A mandatory Volume Blast gate can discard Breakout + Swing / Early Momentum before that separate scanner fires. That is an experiment choice, not verified institutional buying.',
        'The active cumulative liquidity filter requires daily volume >=1,000,000 OR current turnover >=10 crore. It can delay early small/midcap discovery. Retain a liquidity safeguard; test time-of-day normalization rather than removing it after observing winners.',
        'Do not book afternoon exit alerts retrospectively: exports contain trigger times but no corresponding post-alert price path. The implemented explicit-alert exit function exists, but recorded closures have SCANNER WARNING/TRAIL STOP reasons and zero saved exit_alert_exits. No afternoon execution can be verified.',
        'A newly received explicit exit is checked after advance(), which can already freeze a stop/target/widget-warning exit. Audit chronological priority before claiming immediate first-alert execution.',
        'Bar-wick exits depend on an assumed 60-second source lag, not proven per-widget candle timestamps. Snapshot stop/target touch is simulation evidence, not an executable fill.',
        'Only one Rule Lab session remains in the current evidence DB after cleanup. Older saved reports are archived summaries, not a matched multi-session replay. No configuration meets the 10-session promotion or 18-session walk-forward gates.',
        'Chartink 1m order quantities are quantities received over the timeframe, not resting broker depth and not executed flow. The current code description “Resting order quantity” is inaccurate. Daily buy average quantity is mean buyer-initiated trade size, not average daily traded shares.',
        'BANSALWIRE raw -80.53% is corporate-action contaminated. A company filing on NSE confirms a 5-for-1 split with October 16 record date. Exclude it from loser-performance claims; simple split normalization gives about -2.65%, not an 80.53% short opportunity.',
        'No retrospective news story is used to validate a morning entry. Captured news, fundamentals and sector fields do not establish synchronized, symbol-matched catalysts, adjusted sector-relative return or a verified institutional participant identity.'
    ]
    # Correct inherited generic-auditor annotations that do not describe this session/model.
    base.pop('withdrawn_archive',None)
    base.pop('retained_plus_withdrawn_call_records',None)
    base['limitations']=[x for x in base['limitations'] if not x.startswith('130 withdrawn')]
    for v in base['evaluation_versions']:
        for k in list(v):
            if 'core_' in k or k.startswith('unique_core') or k.startswith('confirmed_coverage_quote_safe'):
                del v[k]
    base['early_evaluation_audit']['diagnostic_basis']='Older two-of-three diagnostic only, NOT actual V20 strict admission. Use persisted admission_funnel for actual blockers.'
    audit=dict(session=DAY,generated_at_ist=datetime.now(IST).isoformat(),read_only=True,source_hashes=hashes,
        reconciliation=strategy,entry_diagnostics=entry_diagnostics,
        admission_funnels={configs[h]['version']:f for h,f in funnels.items()},
        movers=movers,additional_unadjusted_loser=extra_loser,paper_positions=paper_rows,
        pattern_store=dict(records=learned[0],distinct_sessions=learned[1]),historical_lab_sessions=historical_sessions,column_consistency=dict(column_consistency),
        findings=findings,proposals=proposals,source_manifest=base['manifest'],corporate_action_source=CA_URL,
        legacy_shadow_note='rules_shadow_2026-10-09.json is shadow-2026-10-09-r2. It has no matching current architecture configuration/call ledger; no success rate is inferred. Current comparison is V20.0 vs rules_shadow.json V20.1.')
    db.rollback();db.close();pdb.rollback();pdb.close()
    assert all(sha(ROOT/name)==digest for name,digest in hashes.items()),'Rules changed during audit'
    (OUT/'evidence.json').write_text(json.dumps(base,indent=2,allow_nan=False))
    (OUT/'reconciliation.json').write_text(json.dumps(audit,indent=2,allow_nan=False))
    (OUT/'rule_proposals.NOT_ACTIVATED.json').write_text(json.dumps(proposals,indent=2,allow_nan=False))
    with (OUT/'paper_positions.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(paper_rows[0]));w.writeheader();w.writerows(paper_rows)
    sections=[]
    def section(title,body):sections.append('<section><h2>'+html.escape(title)+'</h2>'+body+'</section>')
    section('Decision', '<p class="warning">INCOMPLETE SESSION. No live trade recommendation or rule promotion. These are gross paper records, not fills. Main and Shadow did not achieve a verified 2% EOD portfolio return.</p><ol>'+''.join('<li>'+html.escape(s)+'</li>' for s in findings)+'</ol>')
    section('Main versus Shadow: saved noon ledger, not EOD',table(strategy,[('version','Version'),('calls','Calls'),('long','Long'),('short','Short'),('entry_value','Total entry INR'),('booked_pnl','Booked INR'),('open_last_known_pnl','Last-known open INR'),('overall_last_known_pct','Provisional overall %'),('closed','Closed'),('wins','Positive'),('losses','Negative'),('flats','Flat'),('unresolved','Unresolved'),('saved_coverage_pct','Noon coverage %')])+ '<p>Overall % = (booked P/L + last-known open P/L) / sum(quantity × frozen entry price) × 100. This is return on cumulative entry notional, not account equity or required capital. Open positions are all stale relative to EOD. Costs are unmodelled; frozen signal prices may include the configured 0.05% stop adjustment.</p>')
    section('Capture and export audit', '<pre>'+html.escape(json.dumps(base['capture'],indent=2))+'</pre>'+table(base['alert_exports'],[('file','Alert file'),('rows','Rows'),('first_ist','First'),('last_ist','Last'),('declared_occurrences','Declared symbol occurrences'),('enumerated_occurrences','Listed occurrences'),('enumeration_pct','Enumeration %')])+ '<p>Deduplicated union enumerates '+f"{base['alert_union']['enumeration_pct']:.2f}"+'% of declared occurrences. Missing symbols and opposing-alert absence stay UNKNOWN. All endpoint CSVs are limited samples; 15:29 is interpreted from the session context, not an official closing auction price. Per-widget completion and corporate-action adjustment remain unverified.</p>')
    section('Frozen exits: all recorded positive, negative and flat calls',table([r for r in paper_rows if r['closed']],[('version','Version'),('symbol','Symbol'),('side','Side'),('entry_ist','Entry IST'),('exit_ist','Exit IST'),('entry','Entry'),('frozen_exit','Exit'),('last_known_return_pct','Frozen %'),('last_known_pnl','Frozen INR'),('exit_reason','Reason')]))
    section('Top gainers and losers: outcome labels, not reconstructed trades','<p>Raw endpoint rank within the supplied 50-row samples, not a certified NSE-wide ranking. First overlap is alert evidence only; observation-to-endpoint return is hindsight and is not booked profit. No actual current-version call appears for any of these original 20 labels.</p>'+table(movers,[('side','Direction'),('rank','Raw rank'),('symbol','Symbol'),('session_change_pct','Raw session %'),('first_nonconflicting_visible_overlap_ist','First visible non-conflicting confluence IST'),('primary_families','Families'),('first_capture_of_overlap_ist','First capture IST'),('overlap_quote_proxy_ist','First aligned quote IST'),('overlap_quote_proxy','Quote'),('proxy_to_endpoint_directional_pct','Observation-to-endpoint directional % (NOT trade)'),('actual_call_ist','Actual call'),('quarantine','Quality')])+ '<p>BANSALWIRE is excluded. Next raw loser to inspect: '+html.escape(extra_loser['symbol'])+' ('+html.escape(extra_loser['% change'])+'%). Other corporate actions have not been exhaustively cleared. <a href="'+CA_URL+'">Company split filing hosted by NSE</a>.</p>')
    misses=[]
    for m in movers:
        for version,a in m['audit_by_version'].items():
            misses.append(dict(symbol=m['symbol'],version=version,rows=a['rows'],first_confirmed=a['first_confirmed'],blockers=dict(a['blockers'])))
    section('Why endpoint movers were not admitted',table(misses,[('symbol','Symbol'),('version','Version'),('rows','Persisted assessments'),('first_confirmed','First technical confirmation and blockers'),('blockers','Overlapping blocker counts')])+ '<p>These counts are repeated assessments, not independent trades or causal estimates. Zero saved assessments means no qualifying discovery was evaluated during the captured window, not that the stock was absent all day.</p>')
    section('Actual rule behaviour and entry quality',table(entry_diagnostics,[('version','Version'),('n','Calls'),('momentum_and_order_share_both_not_pass','Both momentum and 60% order share not PASS'),('entry_against_15m_supertrend','Against 15m Supertrend'),('catalysts_unknown','Catalyst UNKNOWN'),('entry_score_counts','Score distribution')])+ '<pre>'+html.escape(json.dumps(audit['admission_funnels'],indent=2))+'</pre>')
    section('Rule Lab and pattern learning',table(base['rule_lab_history'],[('name','Variant'),('sessions','Sessions'),('n','Calls'),('closed','Closed'),('positive','Positive'),('negative','Negative'),('flat','Flat'),('closed_positive_pct','Closed positive %'),('mean_closed_pct','Mean closed %'),('median_closed_pct','Median closed %'),('unresolved','Unresolved'),('protection','Protection reached')])+ '<p>Before-14:00 variants duplicate their unrestricted versions because capture ended before 14:00. Do not pool them. All short Lab variants had zero positive closed results in this partial session. Pattern store: '+str(learned[0])+' observations across '+str(learned[1])+' session(s). Exact-family groups are descriptive, overlapping and too immature for promotion.</p>'+table(base['pattern_results'],[('version','Version'),('side','Side'),('families','Exact families'),('n','N'),('closed','Closed'),('positive','Positive'),('negative','Negative'),('mean_closed_pct','Mean closed %'),('unresolved','Unresolved'),('protection_reached','Protection reached')]))
    section('Closing-export sensitivity: matched open subset only',table(strategy,[('version','Version'),('export_matched_open','Open with endpoint quote'),('export_unmatched_open','Open missing endpoint quote'),('export_matched_open_notional','Covered entry notional INR'),('export_subset_hold_pnl','Hold-to-endpoint subset INR'),('export_subset_hold_pct','Covered subset hold %')])+ '<p>This holds matched positions to the export price and ignores unobserved afternoon stops, exits and targets. It is NOT EOD strategy performance. Unmatched positions are excluded from this subset calculation, not assigned zero. Closed positions remain frozen and never get overwritten.</p>')
    ranked=sorted([r for r in base['call_details'] if r['side']=='long'],key=lambda r:-(r.get('observed_mfe_pct') or 0))[:5]
    section('Five recorded long calls with largest observed MFE (retrospective, not a next-session shortlist)',table(ranked,[('version','Version'),('symbol','Symbol'),('grade','Grade'),('call_ist','Call IST'),('entry','Entry'),('latest_stored_ltp','Last captured LTP'),('initial_stop','Initial stop'),('initial_risk_pct','Initial risk %'),('observed_mfe_pct','Observed MFE %'),('observed_mae_pct','Observed MAE %'),('first_plus_one_ist','First observed +1% IST'),('families','Confluence'),('terminal_state','Last state')])+ '<p>Invalidation: original direction-specific stop / applicable exit family / configured time exit, valued only with usable contemporaneous evidence. No overnight carry recommendation; fundamentals, event and gap risk require separate review.</p>')
    section('All immutable calls: audit trail',table(base['call_details'],[('version','Version'),('symbol','Symbol'),('side','Side'),('grade','Grade'),('call_ist','Call IST'),('range_low','Range low'),('range_high','Range high'),('entry','Entry'),('latest_stored_ltp','Last LTP'),('last_quote_ist','Quote IST'),('initial_stop','Initial stop'),('trail','Trail'),('observed_mfe_pct','MFE %'),('observed_mae_pct','MAE %'),('first_plus_one_ist','First +1% IST'),('protection_reached','Protection'),('frozen_signal_return_pct','Frozen %'),('terminal_state','Terminal state')]))
    section('Keep / Test / Reject', '<p>KEEP immutable calls, same-bucket discovery, label-only scores, matching MAST bonus/opposing veto, short cover veto, missing-data watchlist, first-exit freezing, separate Main/Shadow ledgers. TEST only the isolated proposals below. REJECT treating daily average buy size as risk sizing, top-gainer chasing as a proven edge, silently widening stops, fabricated EOD exits, mixing rulesets, and promoting one-day patterns.</p><pre>'+html.escape(json.dumps(proposals,indent=2))+'</pre>')
    section('Next-session checklist','<ol><li>Verify Day/date and alert continuity before 09:20; capture explicit failure/recovery times.</li><li>Track every open symbol continuously even after scanner disappearance; preserve source/exchange timestamps.</li><li>Freeze one documented rule contract. State whether strict three-layer or two-of-three is active; eliminate contradictory labels.</li><li>Record per-entry config hash and source revision. Main/Shadow start times must match for a fair comparison.</li><li>Process quote-backed exit alerts promptly; record pending exits and earliest-event precedence.</li><li>Verify candle start/end and corporate actions before wick-based scoring.</li><li>Run through 15:30 and independently reconcile every open/closed quantity, entry, exit and weighted P/L. No zero-price or zero-return substitutes.</li><li>Only after coverage is adequate, collect at least 10 comparable sessions and an 18-session cost-aware walk-forward. No guaranteed 2% target.</li></ol>')
    section('Sources and provenance','<p>'+html.escape(audit['legacy_shadow_note'])+'</p><p>PDF reference: dated October 9, not proof of today’s unchanged live scanners. Its clipped Institutional Buying condition, direction-neutral Volume Blast and quarantined delivery/sector formulas remain relevant caveats.</p><p><a href="https://chartink.com/articles/scanner/trade-and-order-book-data-now-avaliable/">Chartink field definitions</a>; <a href="https://chartink.com/articles/backtest/backtest-results-faq/">Chartink mixed-timeframe caveats</a>. Web checked October 16; no ex-post news added to entry decisions.</p><pre>'+html.escape(json.dumps(hashes,indent=2))+'</pre>'+table(base['manifest'],[('file','Input'),('bytes','Bytes'),('sha256','SHA256')]))
    page='<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>QuantTrade audited EOD 2026-10-16</title><style>body{background:#0a0e17;color:#dce5f3;font:14px/1.5 system-ui;margin:24px}main{max-width:1600px;margin:auto}h1,h2{color:#5de2bd}section{background:#121a28;border:1px solid #26354b;padding:18px;margin:18px 0;border-radius:8px}.warning{color:#ffc66d;font-weight:650}.scroll{overflow:auto;max-height:650px}table{border-collapse:collapse;min-width:100%;font-size:12px}td,th{padding:7px 10px;border-bottom:1px solid #2a384b;text-align:left;vertical-align:top}th{background:#203047;position:sticky;top:0}pre{white-space:pre-wrap;font-size:12px}a{color:#75ccff}li{margin:8px 0}@media print{.scroll{max-height:none;overflow:visible}body{background:white;color:black}section{background:white}th{position:static}}</style><main><h1>QuantTrade audited EOD — 16 October 2026</h1><p>Prepared '+html.escape(audit['generated_at_ist'])+' · read-only audit · active rules unchanged</p>'+''.join(sections)+'</main></html>'
    (OUT/'EOD_REVIEW.html').write_text(page)
    md='# QuantTrade EOD review — 2026-10-16\n\n'+ '\n\n'.join(f'{i+1}. {s}' for i,s in enumerate(findings))+'\n\n## Reconciliation\n\n```json\n'+json.dumps(strategy,indent=2)+'\n```\n\nSee EOD_REVIEW.html for the full top-10 tables, missed-call reasons, all calls, Lab results and isolated unactivated proposals.\n'
    (OUT/'EOD_REVIEW.md').write_text(md)
    print(json.dumps(dict(reconciliation=strategy,entry_diagnostics=entry_diagnostics,report=str(OUT/'EOD_REVIEW.html')),indent=2))


if __name__=='__main__':
    main()
