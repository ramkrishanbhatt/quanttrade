"""Independent, read-only EOD audit. No changes to rules, ledgers or user servers."""
import collections
import csv
import gzip
import hashlib
import html
import json
import re
import sqlite3
import statistics
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from review_oct16_eod import table
from review_oct15_evidence import num, local, read_csv, overlaps, family

ROOT=Path(__file__).resolve().parent
DAY='2026-10-19'
OUT=ROOT/'output'/('eod_review_'+DAY)
EXPORTS=Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-19_with updated scanner filter ')
START=DAY+'T03:45:00+00:00'
END=DAY+'T10:00:00+00:00'
CA_URL='https://nsearchives.nseindia.com/content/circulars/CML76916.pdf'


def ro(path):
    c=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True,timeout=5)
    c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
    return c


def stats(cs):
    closed=[c for c in cs if c.get('return_frozen') and num(c.get('gain_since_entry_pct')) is not None]
    ret=[c['gain_since_entry_pct'] for c in closed]
    return dict(n=len(cs),closed=len(closed),positive=sum(x>0 for x in ret),negative=sum(x<0 for x in ret),flat=sum(x==0 for x in ret),
        unresolved=len(cs)-len(closed),mean_closed_pct=statistics.mean(ret) if ret else None,median_closed_pct=statistics.median(ret) if ret else None,
        closed_positive_rate=100*sum(x>0 for x in ret)/len(ret) if ret else None,protection=sum(bool(c.get('profit_protection_reached')) for c in cs))


def main():
    e=json.loads((OUT/'evidence.json').read_text())
    # Remove October-15-only archive annotations and old-model diagnostic counts inherited from the base extractor.
    e.pop('withdrawn_archive',None);e.pop('retained_plus_withdrawn_call_records',None)
    e['limitations']=[s for s in e['limitations'] if not s.startswith('130 withdrawn')]
    e['limitations']=[('Two configurations are tracked separately. There is no immutable per-entry code revision proving an unchanged implementation throughout this session.' if s.startswith('Code and rule versions changed intraday') else s) for s in e['limitations']]
    for v in e['evaluation_versions']:
        for k in list(v):
            if 'core_' in k or k.startswith('unique_core') or k.startswith('confirmed_coverage_quote_safe'):v.pop(k)
    e['early_evaluation_audit']['diagnostic_basis']='Older two-of-three comparison, not actual strict V20 admission. Actual blockers are taken from admission_funnel.'
    paths=[ROOT/n for n in ('rules.json','rules_shadow.json','rules_shadow_2026-10-09.json','alert_first_strategy.py','architecture_strategy.py','position_store.py','ASTRA_PERSONAL_EOD_PROMPT.md')]
    hashes={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    db=ro(ROOT/'quanttrade_evidence.sqlite3');pdb=ro(ROOT/'quanttrade_positions.sqlite3')
    calls=[json.loads(r[0]) for r in db.execute('SELECT payload FROM architecture_calls WHERE session=?',(DAY,))]
    all_calls=[json.loads(r[0]) for r in db.execute('SELECT payload FROM architecture_calls')]
    configs={h:json.loads(s) for h,s in db.execute('SELECT hash,config_json FROM architecture_configs')}
    papers=[json.loads(r[0]) for r in pdb.execute('SELECT payload FROM paper_calls')]
    papers=[p for p in papers if p.get('session_date')==DAY]
    saved={v:json.loads(s) for v,s in pdb.execute('SELECT rules_version,payload FROM daily_strategy_summary WHERE session=?',(DAY,))}
    endpoints=collections.defaultdict(set)
    for p in EXPORTS.glob('*.csv'):
        if 'alert_triggers' in p.name:continue
        for r in read_csv(p):
            q=num(r.get('ltp'))
            if q is not None and q>0:endpoints[r['symbol']].add(q)
    endpoints={s:next(iter(qs)) for s,qs in endpoints.items() if len(qs)==1}
    positions=[]
    for p in papers:
        side=p['side'];sign=1 if side=='long' else -1
        entry=num(p.get('entry_price'));qty=num(p.get('quantity'));closed=bool(p.get('return_frozen'))
        value=num(p.get('exit_price')) if closed else num(p.get('ltp'))
        notional=entry*qty if entry and qty is not None else None
        pnl=sign*(value-entry)*qty if value is not None and notional is not None else None
        endpoint=endpoints.get(p['symbol'])
        positions.append(dict(version=p['rules_version'],symbol=p['symbol'],side=side,entry_time=p.get('entry_time'),entry_ist=local(p.get('entry_time')),
            entry=entry,quantity=qty,entry_value=notional,closed=closed,exit_price=num(p.get('exit_price')) if closed else None,
            exit_ist=local(p.get('exit_time')),exit_reason=p.get('exit_reason'),paper_state=p.get('paper_state'),last_ltp=num(p.get('ltp')),
            quote_time=p.get('quote_time'),quote_ist=local(p.get('quote_time')),stale=bool(p.get('quote_stale')),
            frozen_or_last_known_pnl=pnl,return_pct=100*pnl/notional if pnl is not None and notional else None,
            export_ltp=endpoint,hold_to_export_pct=sign*(endpoint/entry-1)*100 if endpoint and entry else None,
            export_open_pnl=sign*(endpoint-entry)*qty if endpoint and entry and qty is not None and not closed else None))
    reconciliation=[];entry_diagnostics=[]
    for h,cfg in configs.items():
        version=cfg['version'];ps=[p for p in positions if p['version']==version];cs=[c for c in calls if c['config_hash']==h]
        if not ps:continue
        d=sum(p['entry_value'] for p in ps if p['entry_value'] is not None)
        closed=[p for p in ps if p['closed']];opened=[p for p in ps if not p['closed']]
        bp=sum(p['frozen_or_last_known_pnl'] for p in closed);op=sum(p['frozen_or_last_known_pnl'] for p in opened)
        covered=[p for p in opened if p['export_open_pnl'] is not None];cn=sum(p['entry_value'] for p in covered)
        cpn=sum(p['export_open_pnl'] for p in covered)
        assert len(ps)==len(cs)==saved[version]['calls']
        assert abs(d-saved[version]['total_entry_value'])<.02
        assert abs(bp-saved[version]['booked_pnl'])<.02
        assert abs(op-saved[version]['open_pnl'])<.02
        reconciliation.append(dict(version=version,hash=h,**stats(cs),long=sum(p['side']=='long' for p in ps),short=sum(p['side']=='short' for p in ps),
            entry_value=d,booked_pnl=bp,last_known_open_pnl=op,provisional_overall_pct=100*(bp+op)/d,
            booked_contribution_pct=100*bp/d,last_known_open_contribution_pct=100*op/d,
            pending=saved[version]['pending'],stale=len(opened),saved_coverage_pct=saved[version]['coverage_pct'],
            first_entry_ist=min(p['entry_ist'] for p in ps),last_entry_ist=max(p['entry_ist'] for p in ps),
            latest_unresolved_quote_ist=max((p['quote_ist'] for p in opened if p['quote_ist']!='UNKNOWN'),default='UNKNOWN'),
            endpoint_matched_open=len(covered),endpoint_unmatched_open=len(opened)-len(covered),endpoint_subset_notional=cn,
            endpoint_subset_hold_pnl=cpn,endpoint_subset_hold_pct=100*cpn/cn if cn else None))
        gs=[c.get('assessment',{}).get('groups',{}) for c in cs]
        entry_diagnostics.append(dict(version=version,n=len(cs),both_momentum_and_order_share_not_pass=sum(g.get('MOMENTUM')!='PASS' and g.get('FLOW')!='PASS' for g in gs),
            supertrend_opposed=sum((1 if c['side']=='long' else -1)*(c['entry_ltp']-num(c.get('entry_technical',{}).get('15m supertrend(7,3)')))<=0 for c in cs if num(c.get('entry_technical',{}).get('15m supertrend(7,3)')) is not None),
            only_breakout_plus_volume_blast=sum(set(c.get('families',[]))=={'BREAKOUT DETECTOR','VOLUME BLAST DETECTOR'} for c in cs),
            news_unknown=sum(c.get('layers',{}).get('catalyst',{}).get('status')=='UNKNOWN' for c in cs),
            score_distribution=dict(collections.Counter(c.get('rank_score') for c in cs))))
    # Persisted reasons are the authoritative actual-rule admission record, not a retrospective threshold reconstruction.
    keys={(r['side'],r['symbol']) for r in e['outcome_labels']}
    main_hash=next(h for h,cfg in configs.items() if 'SHADOW' not in cfg['version'])
    mover_reasons=collections.defaultdict(lambda:dict(n=0,blocker_counts=collections.Counter(),first_confirmation=None))
    funnel=collections.defaultdict(lambda:dict(n=0,blockers=collections.Counter(),early_records=0,early_blockers=collections.Counter()))
    from evidence_budget import assert_poll_complete,session_of  # counts rows as polls: refuse deduplicated sessions
    assert_poll_complete(db,'admission_funnel',session_of(START),session_of(END))
    for obs,h,side,sym,raw,detail in db.execute('SELECT observed,hash,side,symbol,blockers_json,detail_json FROM admission_funnel WHERE observed>=? AND observed<=? ORDER BY observed',(START,END)):
        b=json.loads(raw);f=funnel[h];f['n']+=1;f['blockers'].update(b)
        if local(obs)<'09:30:00':f['early_records']+=1;f['early_blockers'].update(b)
        if (side,sym) in keys:
            m=mover_reasons[(h,side,sym)];m['n']+=1;m['blocker_counts'].update(b)
            if m['first_confirmation'] is None and 'NOT_CONFIRMED' not in b and 'UNIVERSE_EXCLUDED' not in b:
                m['first_confirmation']=dict(ist=local(obs),blockers=b,details=json.loads(detail))
    for r in e['outcome_labels']:
        r['main_admission_audit']=mover_reasons[(main_hash,r['side'],r['symbol'])]
        r['entry_claim']='NO ACTUAL CALL IN STORED CURRENT-VERSION LEDGER' if r['actual_call_ist']=='NONE' else 'RECORDED CALL'
        if r['symbol']=='CCAVENUE':
            r['quarantine']='QUARANTINED: 10 old shares consolidated into 1, resumed 19 Oct; raw +840.35% is not a trading gain.'
            r['corporate_action_url']=CA_URL
            r['illustrative_adjusted_session_pct']=((1+r['session_change_pct']/100)/10-1)*100
    # Column redundancy and missing values are measured from market-hour observations only.
    columns=collections.Counter()
    for raw, in db.execute('SELECT columns_json FROM dashboard_row_history WHERE captured_at_utc>=? AND captured_at_utc<=?',(START,END)):
        r={k.lower():v for k,v in json.loads(raw).items()};columns['rows']+=1
        columns['daily_vwap_equals_15m_vwap']+=r.get('vwap')==r.get('15m vwap')
        columns['ltp_equals_5m_close']+=r.get('ltp')==r.get('5m close')
        columns['sector_field_equals_session_change']+=r.get('stock vs sector %')==r.get('% change')
        columns['delivery_exactly_100']+=num(r.get('delivery %'))==100
    history=[]
    for h,cfg in configs.items():
        for day in sorted({c['session_date'] for c in all_calls}):
            cs=[c for c in all_calls if c['config_hash']==h and c['session_date']==day]
            if cs:history.append(dict(session=day,version=cfg['version'],**stats(cs)))
    time_groups=collections.defaultdict(list)
    for c in calls:
        t=local(c['entry_time'])
        bucket='09:20–09:30' if t<'09:30:00' else '09:30–10:00' if t<'10:00:00' else '10:00–12:00' if t<'12:00:00' else '12:00–14:00' if t<'14:00:00' else '14:00 onward'
        time_groups[(c['rules_version'],c['side'],bucket)].append(c)
    time_cohorts=[dict(version=v,side=s,entry_bucket=b,**stats(cs)) for (v,s,b),cs in sorted(time_groups.items())]
    context=dict(indices=[],sector_status='UNKNOWN: no usable sector table',basis='Captured page context only; not exchange-synchronized relative-return evidence')
    market=db.execute('SELECT captured_at_utc,snapshot_path FROM browser_snapshots WHERE source=? AND captured_at_utc>=? AND captured_at_utc<=? ORDER BY captured_at_utc DESC LIMIT 1',('moneycontrol_market',START,END)).fetchone()
    if market:
        p=ROOT/market[1]
        if p.exists():
            text=json.loads(gzip.decompress(p.read_bytes())).get('body_text','')
            for name,value,change,pct in re.findall(r'(?m)^(SENSEX|NIFTY 50|NIFTY BANK|NIFTY Midcap 100)\n([\d,.]+)\n([+-]?[\d,.]+)\(([+-]?[\d.]+)%\)',text):
                context['indices'].append(dict(name=name,value=num(value),change=num(change),change_pct=num(pct),capture_ist=local(market[0])))
            context.update(source=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest())
    # Read-only native ledger check. Empty feed/call tables are not a successful zero-trade session.
    native_db=ro(ROOT.parent/'quanttrade_next/data/quanttrade_next.sqlite3')
    native={t:native_db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('candles_1m','family_events','calls','positions')}
    native['basis']='Current local native database, excluding FIXTURE DB. No market-data observations or calls stored; performance UNKNOWN.'
    native_db.rollback();native_db.close()
    # Document research history without treating poorly covered sessions as a validated walk-forward sample.
    pair_main={(c['side'],c['symbol']) for c in calls if c['config_hash']==main_hash}
    pair_shadow={(c['side'],c['symbol']) for c in calls if c['config_hash']!=main_hash}
    distinct=len(pair_main|pair_shadow);overlap=len(pair_main&pair_shadow)
    proposals=dict(status='NOT ACTIVATED',base_version=e['active_version'],base_hash=main_hash,
        minimum_review_sessions=10,minimum_walkforward_sessions=18,hypotheses=[
        dict(id='OCT19-H1',decision='KEEP',side='both',horizon='intraday',n=80,
             condition={'AND':['verified_full_history_for_candidate_bucket','fresh_nonconflicting_quote','continuous_post_call_quote_subscription']},
             quote_failure_action='WATCHLIST for new entries; EXIT_PENDING_QUOTE for existing triggered exits; never invent a price',
             required_columns=['instrument identifier','quote exchange/source time','receipt time','alert event/capture time'],
             rationale='74/80 versioned calls remain unresolved. Lifecycle and coverage must be measurable before threshold tuning.',
             failure_mode='A connection heartbeat or recent page fetch can falsely certify an old source quote. Test source-time freshness, not only receipt time.'),
        dict(id='OCT19-H2',decision='TEST',side='both',horizon='intraday',n=80,
             condition={'AND':['same_completed_bucket_discovery',{'AT_LEAST_2_DISTINCT_CREDIT_GROUPS':{'long':{'VOLUME_BREAKOUT_SHARED':['BREAKOUT DETECTOR','VOLUME BLAST DETECTOR'],'MOMENTUM':['EARLY MOMENTUM DISCOVERY'],'DAILY_TREND':['SWING ACCUMULATION BUILDER'],'FLOW_PROXY':['INSTITUTIONAL BUYING DETECTOR']},'short':{'RISK_STRUCTURE':['RISK-OFF / LONG EXIT STATE'],'EXHAUSTION_FLOW_PROXY':['EXHAUSTION + SELLER DOMINANCE DETECTOR']}}}]},
             implementation_note='Credit assignment must avoid double-counting Breakout volume and Volume Blast. Exact primary scanner definitions must be audited; no label-only score bonuses. Freeze all other entry/exit controls.',
             required_columns=['scanner definition/version','same-bucket primary events','directional VWAP','executed ratio','source timestamps'],
             rationale='Dominant long family pair is correlated Breakout + Volume Blast. Compare independent-evidence admission across all candidates, not just endpoint winners.',
             failure_mode='Fewer entries, potentially delayed entries. One pattern with only 1–2 closed observations cannot establish expectancy.'),
        dict(id='OCT19-H3',decision='TEST',side='both',horizon='intraday',n=80,
             condition={'AND':['verified_adjusted_security_master','declared_historical_liquidity_floor','directional_structure',{'AT_LEAST_2_OF':['MOMENTUM_PASS','DIRECTIONAL_ORDER_SHARE_PASS','NUMERIC_PARTICIPATION_PASS']},'unchanged_maximum_extension_and_stop_limits']},
             required_columns=['corporate-action factor and effective date','adjusted prior close','prior20d volume','time-of-day volume history','spread/circuit evidence','current technical columns'],
             rationale='Test early confirmation and historical/time-normalized liquidity rather than waiting for a day-cumulative threshold. CCAVENUE shows why adjustment must precede outcome labels.',
             failure_mode='Looser discovery may increase churn, wide-spread or circuit-locked names. This requires a prospective or fully covered replay population, not a winner-selected replay.')])
    findings=[
        'NO VERIFIED EOD EDGE. Main: 32 calls (24 long, 8 short), 3 priced exits, all losses, 29 unresolved. Shadow: 48 calls (37 long, 11 short), 3 priced exits, all losses, 45 unresolved. Shared names are correlated, not additional independent trades.',
        'Capture quality dominates the interpretation: 56 market-hour dashboard snapshots, median spacing 72 seconds, 17 gaps above three minutes and a maximum gap of 112 minutes 4 seconds (09:42:42–11:34:46). Last market-hour capture was 15:25:41, not a verified closing mark.',
        'Raw source fetches continued after close but show the 15:29 dashboard bucket. After-hours refreshes cannot be used as earlier entry, stop or exit evidence. The afternoon alert history was last captured in-session at 14:54:26.',
        'Main first short was 09:26:35; first long was 11:34:46. Daily-VWAP-only early evaluation is present. The missed morning cannot honestly be blamed on a mandatory pre-09:30 15m gate; the capture outage plus actual admission blockers must be separated.',
        'Saved provisional weighted return: Main +0.0687%, Shadow -0.0184%. Both include stale open marks. Their booked contributions are negative. Neither is a verified EOD portfolio return, nor a return on account equity.',
        'All unresolved positions are pending without exit quotes. A stale +1% or +2% excursion is not booked profit. There are only three unique securities among the six versioned exits: RIR, AYE and STYLEBAAZA.',
        'Current strict V20 differs from the older Astra brief and V19 two-of-three contract: late Structure uses Daily VWAP and 15m VWAP, not required 15m Supertrend; executed ratio and same-bucket participation are mandatory, momentum/order-share are not. Candidate display caps are not daily trade budgets.',
        f"Column redundancy: {columns['daily_vwap_equals_15m_vwap']}/{columns['rows']} rows have identical daily and 15m VWAP; {columns['ltp_equals_5m_close']}/{columns['rows']} have LTP equal to current 5m Close. Treat repeated inputs as correlated, and current bars as completion-unverified.",
        f"Quarantined custom columns: delivery equals 100 in {columns['delivery_exactly_100']}/{columns['rows']} rows; sector-relative field equals stock session change in {columns['sector_field_equals_session_change']}/{columns['rows']} rows. These do not establish delivery quality or sector-relative strength.",
        'Only 36.32% of declared alert-symbol occurrences are enumerated in the export union. Missing membership is UNKNOWN, not proof of no opposing alert or a valid complete-universe test. Eleven scanner exports have 50 rows; Institutional Buying has 32.',
        'The raw +840.35% CCAVENUE label is quarantined. NSE circular CML76916 confirms trading resumed October 19 after consolidation from face value Re1 to Rs10, with a new ISIN. Illustrative scaling of the raw percentage gives -5.965%, not +840.35%; an official adjusted close is still needed.',
        'News capture stopped at 09:42:42 and Axis portfolio capture at 09:33:58. Do not call these live EOD news or broker holdings. No symbol-matched material-news veto was recorded for today’s admitted calls; market/sector context cannot bypass missing technical evidence.',
        'The native Upstox database contains no stored candles, family events, calls or positions. Do not interpret its empty ledger as a profitable or deliberately selective zero-trade day.',
        'Last captured market context at 15:25:42 showed NIFTY 50 -1.18%, SENSEX -1.24%, NIFTY BANK -0.65% and NIFTY Midcap 100 -1.25%. Longs dominated both ledgers despite this late-session weakness. This is context, not proof of entry-time conditions or causation; a synchronized sector table was unavailable.',
        'Pattern Learning now spans two retained sessions, both with material coverage problems. The available Rule Lab closed returns are weak; no pattern is mature enough for production promotion or a claimed win probability.'
    ]
    audit=dict(session=DAY,generated_at_ist=datetime.now(ZoneInfo('Asia/Kolkata')).isoformat(),read_only=True,active_rules_changed=False,
        reconciliation=reconciliation,positions=positions,entry_diagnostics=entry_diagnostics,columns=dict(columns),
        capture=e['capture'],alert_audit=e['alert_exports'],alert_union=e['alert_union'],movers=e['outcome_labels'],
        history=history,native=native,time_cohorts=time_cohorts,market_context=context,unique_side_symbols=distinct,overlap_side_symbols=overlap,
        funnel={configs[h]['version']:v for h,v in funnel.items() if h in configs},findings=findings,proposals=proposals,
        source_hashes=hashes,input_manifest=e['manifest'],corporate_action_url=CA_URL,
        source_limits='Gross snapshot observations; unknown costs, spread, fills, hidden extrema and corporate actions for other symbols. Call-to-export holding studies are not realized strategy returns.')
    db.rollback();db.close();pdb.rollback();pdb.close()
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==v for p,v in hashes.items()),'Live code/rules changed during analysis'
    (OUT/'evidence.json').write_text(json.dumps(e,indent=2,allow_nan=False))
    (OUT/'reconciliation.json').write_text(json.dumps(audit,indent=2,allow_nan=False))
    (OUT/'rule_proposals.NOT_ACTIVATED.json').write_text(json.dumps(proposals,indent=2,allow_nan=False))
    for name,rows in [('paper_positions',positions),('top10_labels_audited',e['outcome_labels']),('historical_calls',history)]:
        if not rows:continue
        with (OUT/(name+'.csv')).open('w',newline='') as f:
            fields=list(dict.fromkeys(k for r in rows for k in r));w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
            w.writerows({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items()} for r in rows)
    sections=[]
    def section(title,body):sections.append('<section><h2>'+html.escape(title)+'</h2>'+body+'</section>')
    section('Personal decision summary','<p class="warn">INCOMPLETE SESSION. No EOD live-trade recommendation and no rule promotion. All figures are paper/signal observations, not broker fills.</p><ol>'+''.join('<li>'+html.escape(s)+'</li>' for s in findings)+'</ol>')
    section('Main versus Shadow: reconcile money before percentages',table(reconciliation,[('version','Version'),('n','Calls'),('long','Long'),('short','Short'),('entry_value','Total entry INR'),('booked_pnl','Frozen booked INR'),('last_known_open_pnl','Stale open INR'),('provisional_overall_pct','PROVISIONAL overall %'),('booked_contribution_pct','Booked contribution %'),('closed','Closed'),('unresolved','Unresolved'),('saved_coverage_pct','Saved valued coverage %')])+'<p>Denominator = sum(frozen quantity × entry price) across today’s entries per version. This is cumulative entry notional, not required account capital, short margin or account-equity return. Stale open marks are included by the legacy summary and disclosed, not certified as EOD values. Costs are unmodelled; simulated stops include the configured 0.05% stop adjustment.</p>')
    section('All priced exits',table([r for r in positions if r['closed']],[('version','Version'),('symbol','Symbol'),('side','Side'),('entry_ist','Entry IST'),('exit_ist','Exit IST'),('entry','Entry'),('quantity','Qty'),('exit_price','Frozen exit'),('return_pct','Frozen %'),('frozen_or_last_known_pnl','P/L INR'),('exit_reason','Reason')])+'<p>The six rows represent three unique securities across overlapping versions. Zero positive exits is a closed-sample observation, not a claim that all 80 calls lost. The other 74 remain unresolved.</p>')
    section('Capture audit', '<pre>'+html.escape(json.dumps(e['capture'],indent=2))+'</pre>'+table(e['alert_exports'],[('file','Export'),('rows','Rows'),('first_ist','First IST'),('last_ist','Last IST'),('declared_occurrences','Declared occurrences'),('enumerated_occurrences','Listed occurrences'),('enumeration_pct','Listed %')])+ '<p>Do not confuse captures, rows, repeated evaluations, alert occurrences, unique symbols and actual calls. Per-widget clocks, candle completion, exchange holiday/CA adjustment and execution prices remain unverified.</p>')
    section('Top-10 outcome tables: raw export ranking', '<p>These are the largest changes within supplied capped scanner samples, not an independently certified NSE-wide top ten. CCAVENUE is quarantined; the next unadjusted gain label is KMSUGAR +10.86%. Other securities have not received exhaustive corporate-action clearance. UNKNOWN confluence may mean truncated membership, not absence.</p>'+table(e['outcome_labels'],[('side','Side'),('rank','Raw rank'),('symbol','Symbol'),('session_change_pct','Raw session %'),('endpoint_ltp','15:29 export LTP'),('first_alert_ist','First listed alert IST'),('first_nonconflicting_visible_overlap_ist','First visible confluence IST'),('primary_families','Primary families'),('first_capture_of_overlap_ist','Confluence first captured IST'),('first_dashboard_ist','First dashboard IST'),('first_dashboard_ltp','First dashboard LTP'),('overlap_quote_proxy_ist','Quote aligned to first confluence'),('proxy_to_endpoint_directional_pct','Aligned-observation to endpoint % (NOT a trade)'),('actual_call_ist','Recorded call IST'),('actual_call_to_endpoint_pct','Actual call-to-export holding %'),('quarantine','Evidence quality')])+'<p>No actual Main/Shadow call matches any of these original 20 endpoint labels. An observation-to-endpoint move is hindsight, not achievable profit or a reconstructed entry.</p><p><a href="'+CA_URL+'">NSE consolidation circular for CCAVENUE</a></p>')
    misses=[dict(symbol=r['symbol'],side=r['side'],**r['main_admission_audit']) for r in e['outcome_labels']]
    section('Why top movers were not Main calls',table(misses,[('symbol','Symbol'),('side','Side'),('n','Saved assessments'),('first_confirmation','First technical confirmation with remaining blockers'),('blocker_counts','Overlapping actual blocker counts')])+ '<p>Rows are repeated assessments, not independent attempts or trades. A technical confirmation is not entry admission. The first confirmation may be after a price move or after a capture gap.</p>')
    section('Current rule behaviour and column audit',table(entry_diagnostics,[('version','Version'),('n','Entries'),('both_momentum_and_order_share_not_pass','Neither momentum nor order share PASS'),('supertrend_opposed','Entry opposes 15m ST'),('only_breakout_plus_volume_blast','Only Breakout + Volume Blast'),('news_unknown','Catalyst UNKNOWN'),('score_distribution','Scores, not win probabilities')])+ '<pre>'+html.escape(json.dumps(dict(columns=columns,actual_admission_funnel=audit['funnel']),indent=2))+'</pre><p>Chartink defines 1m order quantities as orders received over the timeframe, not standing broker depth or executed institutional flow. The code’s resting-order label is inaccurate. Daily buy average quantity is average buyer-initiated trade size, not daily traded volume.</p>')
    section('Market, sector and news context',table(context['indices'],[('name','Captured index'),('value','Value'),('change_pct','Session change %'),('capture_ist','Page capture IST')])+'<p>These are page-reported late-session observations, not official closing prices or an entry-time regime series. Sector performance and stock-relative strength remain UNKNOWN. Moneycontrol news capture ended at 09:42:42; no later news item is used to justify an earlier entry. The market snapshot helps frame why long-heavy exposure deserves testing, but cannot establish that a market-regime veto would have improved results.</p>')
    section('Side and entry-time cohorts',table(time_cohorts,[('version','Version'),('side','Side'),('entry_bucket','Entry bucket IST'),('n','N'),('closed','Closed'),('positive','Positive'),('negative','Negative'),('unresolved','Unresolved'),('mean_closed_pct','Mean closed %'),('protection','Protection reached')])+'<p>All retained calls are Grade 1 / DIAMOND. A high rank is an input score, not a calibrated probability. Empty early-long cohorts are not proof that no morning opportunities existed.</p>')
    ranked=sorted(e['call_details'],key=lambda c:-(c.get('observed_mfe_pct') or 0))[:5]
    section('Observed leaders: retrospective, not recommendations',table(ranked,[('symbol','Symbol'),('side','Side'),('version','Version'),('grade','Grade'),('call_ist','Call IST'),('entry','Entry'),('latest_stored_ltp','Last LTP'),('last_quote_ist','Quote IST'),('initial_stop','Initial stop'),('initial_risk_pct','Initial risk %'),('observed_mfe_pct','MFE %'),('observed_mae_pct','MAE %'),('first_plus_one_ist','First captured +1%'),('families','Confluence'),('terminal_state','State')])+ '<p>All listed leaders are stale/pending, not booked winners. Invalidation remains original directional stop, applicable exit alert or time exit with a valid quote. No intraday loser is converted into a multiday investment; overnight events, gap risk and fundamentals need separate evidence.</p>')
    section('Every immutable call',table(e['call_details'],[('version','Version'),('symbol','Symbol'),('side','Side'),('grade','Grade'),('call_ist','Call IST'),('range_low','Range low'),('range_high','Range high'),('entry','Fixed entry'),('latest_stored_ltp','Last LTP'),('last_quote_ist','Quote IST'),('initial_stop','Initial stop'),('trail','Trail'),('observed_mfe_pct','Observed MFE %'),('observed_mae_pct','Observed MAE %'),('first_plus_one_ist','First +1% IST'),('protection_reached','Protection reached'),('frozen_signal_return_pct','Frozen exit %'),('terminal_state','State')]))
    section('Pattern Learning and exact family combinations',table(e['pattern_results'],[('version','Version'),('side','Side'),('families','Exact families'),('n','N'),('closed','Closed'),('positive','Positive'),('negative','Negative'),('unresolved','Unresolved'),('mean_closed_pct','Mean closed %'),('protection_reached','Protection reached')])+ '<p>Long Breakout + Volume Blast dominates but shares volume evidence. There are too few closed observations per combination to select a profitable pattern. AUROPHARMA short, MANINDS and BLUESTARCO show favourable excursions, not confirmed booked profits. Unresolved survival is not evidence of a good stop.</p>')
    lab_fields=[('name','Variant'),('sessions','Sessions'),('n','Calls'),('closed','Closed'),('positive','Positive'),('negative','Negative'),('closed_positive_pct','Closed positive %'),('mean_closed_pct','Mean closed %'),('median_closed_pct','Median closed %'),('unresolved','Unresolved'),('protection','Protection reached')]
    section('Rule Lab: October 19',table(e['rule_lab_today'],lab_fields)+'<p>Short Breakdown, Volume Confirmed and Short Continuation remain separate experiments. No positive closed short results were recorded today; most short trials remain unresolved. Stops/entry horizons differ from Main/Shadow, so rates are not directly comparable.</p>')
    section('Retained history: October 16 and 19',table(history,[('session','Session'),('version','Version'),('n','N'),('closed','Closed'),('positive','Positive'),('negative','Negative'),('flat','Flat'),('unresolved','Unresolved'),('mean_closed_pct','Mean closed %'),('protection','Protection')])+table(e['rule_lab_history'],lab_fields)+'<p>Only two retained market sessions are present. They are not a clean full-coverage walk-forward sample. Source-code revisions and missing-price selection can change outcomes even with identical rule hashes. Archive earlier audits separately; do not reconstruct deleted history.</p>')
    section('Endpoint sensitivity: matched unresolved subset only',table(reconciliation,[('version','Version'),('endpoint_matched_open','Matched unresolved'),('endpoint_unmatched_open','Missing export quote'),('endpoint_subset_notional','Covered entry notional INR'),('endpoint_subset_hold_pnl','Covered holding-study INR'),('endpoint_subset_hold_pct','Covered holding-study %')])+ '<p>These figures hold matched open positions to exported 15:29 prices and ignore unknown intervening stops, targets and alerts. They are NOT EOD strategy returns. Missing positions are not assigned zero. Previously closed rows stay frozen.</p>')
    section('Separate Upstox native application', '<pre>'+html.escape(json.dumps(native,indent=2))+'</pre><p>The FIXTURE database is excluded. A running web server without stored market observations is not validated real-time operation.</p>')
    section('Keep / Test / Reject and not-activated proposals','<p>KEEP immutable/versioned calls, explicit missing-data states, prior-stop chronology, label-only outcomes and separate ledgers. TEST only after sufficient quote coverage. REJECT daily-profit guarantees, winner-only threshold optimization, pooling overlapping variants, stale EOD returns and backdated exits.</p><pre>'+html.escape(json.dumps(proposals,indent=2))+'</pre>')
    section('Next-session checklist','<ol><li>Preflight before 09:20: correct session/date, gap-free alert history, quote coverage and no stale source clock.</li><li>Maintain quotes for every called symbol after it disappears from scanner tables. Verify a post-alert quote and frozen exit reconciliation.</li><li>Log the reason for collector gaps; do not guess that network, browser, sleep or rule logic caused them without diagnostics.</li><li>Freeze a documented rule contract and store full config/source revision. Do not silently change native and Chartink modes together.</li><li>Resolve duplicate VWAP evidence, sector alias and delivery formula before using them as extra confirmations.</li><li>Keep a corporate-action/ISIN quarantine before outcomes or historical calculations.</li><li>Record costs/spread assumptions and report both count and notional quote coverage.</li><li>Capture through close. Test fresh quote-backed time exit, pending exit and restart recovery. EOD review must not invent prices.</li><li>Collect at least ten comparable, adequately covered sessions before promotion review and eighteen cost-aware walk-forward sessions before execution discussion.</li></ol>')
    section('Sources and provenance','<p>Astra brief reviewed; its older 3-long/2-short budget and four-group description do not describe current V20 strict execution. The October-9 PDF is a historical scanner/column reference, not certification of current live formulas. Legacy shadow-2026-10-09-r2 is not today’s V20.1 Shadow and has no current comparable call ledger.</p><p><a href="'+CA_URL+'">NSE CML76916 (15 October 2026)</a>; <a href="https://chartink.com/articles/scanner/trade-and-order-book-data-now-avaliable/">Official Chartink field definitions</a>. No post-event news is used as morning-entry evidence. Market/sector relative-return series remains UNKNOWN without verified synchronized prices and mappings.</p><pre>'+html.escape(json.dumps(hashes,indent=2))+'</pre>'+table(e['manifest'],[('file','Input file'),('bytes','Bytes'),('sha256','SHA256')]))
    css='body{margin:24px;background:#0a0e17;color:#dce6f4;font:14px/1.5 system-ui}main{max-width:1600px;margin:auto}h1,h2{color:#59dfbd}section{background:#121b29;border:1px solid #26354b;border-radius:8px;padding:18px;margin:18px 0}.warn{color:#ffcc79;font-weight:650}.scroll{overflow:auto;max-height:660px}table{border-collapse:collapse;min-width:100%;font-size:12px}th,td{padding:7px 10px;border-bottom:1px solid #29374b;text-align:left;vertical-align:top}th{position:sticky;top:0;background:#203047}pre{white-space:pre-wrap;font-size:12px}a{color:#81caff}li{margin:8px 0}@media print{body{background:white;color:black}section{background:white}.scroll{max-height:none;overflow:visible}th{position:static}}'
    page='<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>QuantTrade audited EOD '+DAY+'</title><style>'+css+'</style><main><h1>QuantTrade EOD audit — 19 October 2026</h1><p>Generated '+html.escape(audit['generated_at_ist'])+' · read-only · live code/rules unchanged</p>'+''.join(sections)+'</main></html>'
    (OUT/'EOD_REVIEW.html').write_text(page)
    (OUT/'EOD_REVIEW.md').write_text('# QuantTrade EOD audit — 19 October 2026\n\n'+'\n\n'.join(f'{i+1}. {s}' for i,s in enumerate(findings))+'\n\n## Reconciled version results\n\n```json\n'+json.dumps(reconciliation,indent=2)+'\n```\n\nFull top-10 tables, call details, cohorts and proposals: EOD_REVIEW.html.\n')
    print(json.dumps(dict(reconciliation=reconciliation,entry_diagnostics=entry_diagnostics,columns=columns,unique_side_symbols=distinct,overlap_side_symbols=overlap,report=str(OUT/'EOD_REVIEW.html')),indent=2))


if __name__=='__main__':main()
