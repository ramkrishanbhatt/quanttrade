"""Read-only EOD evidence audit. Outputs never feed the live rule engine."""
import argparse
import collections
import csv
import hashlib
import html
import json
import math
import re
import sqlite3
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
IST = ZoneInfo('Asia/Kolkata')
BULL = {'BREAKOUT DETECTOR', 'EARLY MOMENTUM DISCOVERY', 'INSTITUTIONAL BUYING DETECTOR',
        'SWING ACCUMULATION BUILDER', 'VOLUME BLAST DETECTOR'}
BEAR = {'RISK-OFF / LONG EXIT STATE', 'EXHAUSTION + SELLER DOMINANCE DETECTOR'}
SUPPORT = {'TOP GAINER DETECTOR', 'TOP LOSER DETECTOR', 'SHORT EXIT (COVER EXIT)',
           'SCANNER GROUP A — FRESH WEEKLY BULL CROSS', 'SCANNER GROUP B — FRESH WEEKLY BEAR CROSS'}


def num(v):
    try:
        n = float(str(v).replace(',', ''))
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def dt(s):
    return datetime.fromisoformat(s)


def local(s):
    return dt(s).astimezone(IST).strftime('%H:%M:%S') if s else 'UNKNOWN'


def avg(xs):
    return statistics.mean(xs) if xs else None


def med(xs):
    return statistics.median(xs) if xs else None


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return [{k.lower().strip(): v for k, v in row.items()} for row in csv.DictReader(stream)]


def family(name):
    return next((f for f in sorted(BULL | BEAR | SUPPORT, key=len, reverse=True) if f in name.upper()), None)


def bucket_end(s):
    t = dt(s).astimezone(IST)
    floor = t.replace(second=0, microsecond=0)
    step = (5 - floor.minute % 5) % 5
    if t.second or t.microsecond:
        step = step or 5
    return (floor + timedelta(minutes=step)).isoformat()


def overlaps(ledger):
    """Observed family membership only; no dashboard or outcome-price lookahead."""
    grouped = collections.defaultdict(lambda: collections.defaultdict(set))
    for (f, t), record in ledger.items():
        for s in record['symbols']:
            grouped[s][bucket_end(t)].add(f)
    out = collections.defaultdict(list)
    for s, buckets in grouped.items():
        for t, fs in sorted(buckets.items()):
            for side, prim in [('long', BULL), ('short', BEAR)]:
                matched = fs & prim
                supported = side == 'short' and bool(matched) and 'TOP LOSER DETECTOR' in fs
                if len(matched) < 2 and not supported:
                    continue
                conflict = bool(fs & BEAR) if side == 'long' else len(fs & BULL) >= 2
                out[(side, s)].append(dict(time=t, primary=sorted(matched),
                    support_path=supported and len(matched) < 2, visible_conflict=conflict))
    return out


def call_stats(calls):
    closed = [c for c in calls if c.get('return_frozen') and num(c.get('gain_since_entry_pct')) is not None]
    returns = [num(c['gain_since_entry_pct']) for c in closed]
    return dict(n=len(calls), closed=len(closed), positive=sum(x > 0 for x in returns),
                negative=sum(x < 0 for x in returns), flat=sum(x == 0 for x in returns),
                unresolved=len(calls)-len(closed), stale_unresolved=sum(not c.get('return_frozen') and bool(c.get('quote_stale')) for c in calls),
                closed_positive_pct=100*sum(x > 0 for x in returns)/len(returns) if returns else None,
                mean_closed_pct=avg(returns), median_closed_pct=med(returns),
                protection_reached=sum(bool(c.get('profit_protection_reached')) for c in calls))


def add_withdrawn_archive(result):
    """Preserve withdrawn evidence as its own population; never restore DB rows."""
    path=ROOT/'backups/pre_alert_reader_20261015/deleted_v7_rows.json'
    if not path.exists():
        result['withdrawn_archive']={'available':False}
        return result
    raw=json.loads(path.read_text())
    calls=[json.loads(r['payload']) for r in raw.get('rows',{}).get('architecture_calls',[])]
    calls=[c for c in calls if c.get('session_date')==result['session']]
    details=[dict(symbol=c['symbol'],side=c['side'],call_ist=local(c.get('entry_time')),entry=c.get('entry_ltp'),
        fixed_range=[c.get('entry_range_low'),c.get('entry_range_high')],initial_stop=c.get('initial_stop'),trail=c.get('trailing_stop'),
        last_ltp=c.get('ltp'),mfe_pct=c.get('mfe_pct'),mae_pct=c.get('mae_pct'),protection_reached=c.get('profit_protection_reached'),
        status_at_withdrawal=c.get('lifecycle_status'),return_frozen=c.get('return_frozen'),
        frozen_signal_return_pct=c.get('gain_since_entry_pct') if c.get('return_frozen') else None,
        last_observation_ist=local(c.get('last_observed_capture'))) for c in calls]
    result['withdrawn_archive']=dict(available=True,source=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        version=raw.get('rules_version'),config_hash=raw.get('config_hash'),
        removal_note=str(ROOT/'ALERT_READER_FIX_2026-10-15.md'),
        basis='Archived at withdrawal around 12:58 IST; no continued tracking is inferred',
        first_call_ist=local(min(c['entry_time'] for c in calls)) if calls else None,
        last_call_ist=local(max(c['entry_time'] for c in calls)) if calls else None,
        results_by_side=[dict(side=side,**call_stats([c for c in calls if c['side']==side])) for side in ('long','short')],
        summary=call_stats(calls),details=details)
    result['retained_plus_withdrawn_call_records']=len(result['call_details'])+len(calls)
    result['limitations'].append('130 withdrawn V19.10 calls survive in a backup; they are a separate population stopped at withdrawal, not silently missing trades or zero issued calls.')
    for mover in result['outcome_labels']:
        mover['matching_withdrawn_calls']=[x for x in details if x['symbol']==mover['symbol'] and x['side']==mover['side']]
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--session', default='2026-10-15')
    parser.add_argument('--exports', type=Path, default=Path('/Users/ramkrishanbhatt/Desktop/QuantTrade_2026-10-15_with updated scanner filter '))
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    day, folder = args.session, args.exports
    out = args.out or ROOT / 'output' / ('eod_review_' + day)
    out.mkdir(parents=True, exist_ok=True)
    start = datetime.fromisoformat(day+'T09:15:00').replace(tzinfo=IST).astimezone(timezone.utc).isoformat()
    end = datetime.fromisoformat(day+'T15:30:00').replace(tzinfo=IST).astimezone(timezone.utc).isoformat()
    active_path = ROOT / 'rules.json'
    active_hash = hashlib.sha256(active_path.read_bytes()).hexdigest()
    active = json.loads(active_path.read_text())
    db = sqlite3.connect(f'file:{ROOT / "quanttrade_evidence.sqlite3"}?mode=ro', uri=True, timeout=5)
    db.execute('PRAGMA query_only=ON')
    db.execute('BEGIN')
    manifest = []
    for p in sorted(folder.iterdir()):
        if p.suffix.lower() in ('.csv', '.html'):
            manifest.append(dict(file=str(p), bytes=p.stat().st_size,
                                 sha256=hashlib.sha256(p.read_bytes()).hexdigest()))
    print('Reading export alerts', flush=True)
    alert_rows = {}; export_audit = []
    for p in sorted(folder.glob('all_alert_triggers*.csv')):
        rows = read_csv(p); declared = listed = truncated = 0; times = []
        for r in rows:
            t = datetime.strptime(r['triggered at'], '%a, %b %d, %Y %I:%M %p').replace(tzinfo=IST)
            if t.date().isoformat() != day:
                continue
            f = family(r['alert name'])
            if not f:
                continue
            syms = set(filter(None, (x.strip() for x in r['stocks'].split(','))))
            count = num(r['count']); declared += count or 0; listed += len(syms)
            truncated += count is not None and len(syms) < count
            times.append(t.isoformat())
            record = alert_rows.setdefault((f,t.isoformat()), dict(symbols=set(), declared=count, files=[]))
            record['symbols'].update(syms); record['files'].append(p.name)
        export_audit.append(dict(file=p.name, rows=len(rows), first_ist=local(min(times)), last_ist=local(max(times)),
            declared_occurrences=declared, enumerated_occurrences=listed, truncated_rows=truncated,
            enumeration_pct=100*listed/declared if declared else None))
    overlap = overlaps(alert_rows)
    unique_declared = sum(r['declared'] or 0 for r in alert_rows.values())
    unique_listed = sum(len(r['symbols']) for r in alert_rows.values())
    exported_buckets = sorted({t for f,t in alert_rows})
    early_overlap = {side:sum(any(local(b['time'])=='09:20:00' for b in bs) for (s,sym),bs in overlap.items() if s==side) for side in ('long','short')}
    early_unopposed = {side:sum(any(local(b['time'])=='09:20:00' and not b['visible_conflict'] for b in bs) for (s,sym),bs in overlap.items() if s==side) for side in ('long','short')}
    export_endpoints = collections.defaultdict(list); scanner_audit = []
    for p in sorted(folder.glob('*.csv')):
        if 'alert_triggers' in p.name:
            continue
        rows = read_csv(p)
        scanner_audit.append(dict(file=p.name, rows=len(rows), row_cap_possible=len(rows)>=50,
                                  raw_dates=sorted({r.get('date') for r in rows})))
        for r in rows:
            if num(r.get('ltp')) is not None:
                export_endpoints[r['symbol']].append((r['date'], num(r['ltp'])))
    endpoint_conflicts = {s: sorted({q for _,q in rs}) for s,rs in export_endpoints.items() if len({q for _,q in rs})>1}
    endpoints = {s:rs[0][1] for s,rs in export_endpoints.items() if s not in endpoint_conflicts}

    print('Reading market-hour captures and quotes', flush=True)
    snapshot_rows = db.execute('SELECT id,captured_at_utc,source,completed_bucket_text,capture_metadata_json FROM browser_snapshots WHERE captured_at_utc>=? AND captured_at_utc<=? ORDER BY captured_at_utc,id', (start,end)).fetchall()
    source_times = collections.defaultdict(list)
    for sid,t,source,bucket,meta in snapshot_rows:
        source_times[source].append(t)
    times = source_times['chartink_dashboard']
    spacing = [(dt(b)-dt(a)).total_seconds() for a,b in zip(times,times[1:])]
    gaps = [dict(start_ist=local(a),end_ist=local(b),minutes=s/60) for a,b,s in zip(times,times[1:],spacing) if s>180]
    capture = dict(sources={s:dict(n=len(ts),first_ist=local(ts[0]),last_ist=local(ts[-1])) for s,ts in source_times.items()},
                   median_spacing_seconds=med(spacing),max_spacing_seconds=max(spacing) if spacing else None,gaps_over_3_minutes=gaps,
                   closing_quote_coverage=bool(times and dt(times[-1])>=dt(end)-timedelta(minutes=1)),
                   snapshot_max_id=max((r[0] for r in snapshot_rows),default=None))
    quotes = collections.defaultdict(dict); quote_families = collections.defaultdict(set)
    field_counts = collections.Counter(); early_field_counts = collections.Counter(); raw_rows = 0
    early_samples = 0
    for s,t,f,raw in db.execute('SELECT symbol,captured_at_utc,scanner_family,columns_json FROM dashboard_row_history WHERE captured_at_utc>=? AND captured_at_utc<=? ORDER BY captured_at_utc',(start,end)):
        row = {k.lower():v for k,v in json.loads(raw).items()}; q = num(row.get('ltp')); raw_rows += 1
        early = dt(t).astimezone(IST).strftime('%H:%M') < '09:30'
        early_samples += early
        for k in ('ltp','vwap','15m vwap','15m supertrend(7,3)','5m open','5m close','5m high','5m low','1m open','1m buy orders quantity','1m sell order quantity','5m buy/sell qty ratio','vo 20 sma - v/smar','daily buy avg qty'):
            if num(row.get(k)) is not None:
                field_counts[k] += 1; early_field_counts[k] += early
        if q is not None and q>0:
            quotes[s].setdefault(t,set()).add(q)
            quote_families[(s,t)].add(f)
    conflicts = []; clean_quotes = {}
    for s,stamps in quotes.items():
        good = []
        for t,qs in sorted(stamps.items()):
            if len(qs)>1:
                conflicts.append(dict(symbol=s,time=t,quotes=sorted(qs)))
            else:
                good.append(dict(time=t,ltp=next(iter(qs))))
        clean_quotes[s] = good
    capture.update(dashboard_rows=raw_rows,unique_symbols=len(quotes),conflicting_symbol_capture_intervals=len(conflicts),
                   field_available_rows=dict(field_counts),early_rows=early_samples,early_field_available_rows=dict(early_field_counts))
    configs = {h:json.loads(raw) for h,raw in db.execute('SELECT hash,config_json FROM architecture_configs')}
    calls = [json.loads(raw) for raw, in db.execute('SELECT payload FROM architecture_calls WHERE session=?',(day,))]
    calls.sort(key=lambda c:(c['entry_time'],c['symbol'],c['side']))
    version_stats = []; call_details = []; summaries = collections.defaultdict(list)
    for c in calls:
        summaries[(c['config_hash'],c['side'])].append(c)
        sign = 1 if c['side']=='long' else -1
        exit_t = c.get('exit_signal_time') if c.get('return_frozen') else None
        path = [p for p in clean_quotes.get(c['symbol'],[]) if c['entry_time']<=p['time']<=(exit_t or end)]
        returns = [(p['time'],sign*(p['ltp']/c['entry_ltp']-1)*100) for p in path]
        first_one = next((t for t,v in returns if v>=1),None)
        endpoint = endpoints.get(c['symbol'])
        qlast = next(reversed(clean_quotes.get(c['symbol'],[])),None)
        if endpoint is None and qlast:
            endpoint = qlast['ltp']
        entry_row = c.get('entry_technical') or c.get('technical') or {}
        initial_risk = abs(c['entry_ltp']-c['initial_stop'])/c['entry_ltp']*100
        book = num(c.get('gain_since_entry_pct')) if c.get('return_frozen') else None
        call_details.append(dict(version=c['rules_version'],hash=c['config_hash'],symbol=c['symbol'],side=c['side'],grade=c.get('tier'),
            call_ist=local(c['entry_time']),entry_time=c['entry_time'],first_confluence_ist=local(c.get('first_discovery')),
            latest_confluence_ist=local(c.get('latest_confluence')),entry=c['entry_ltp'],range_low=c.get('entry_range_low'),range_high=c.get('entry_range_high'),
            initial_stop=c['initial_stop'],initial_risk_pct=initial_risk,trail=c.get('trailing_stop'),target1=c.get('target1'),target2=c.get('target2'),
            latest_stored_ltp=c.get('ltp'),last_quote_ist=local(c.get('last_observed_capture')),quote_stale=c.get('quote_stale'),
            endpoint_or_last_ltp=endpoint,endpoint_directional_return_pct=sign*(endpoint/c['entry_ltp']-1)*100 if endpoint else None,
            frozen_signal_return_pct=book,exit_ist=local(exit_t),exit_price=c.get('exit_signal_ltp'),terminal_state=c.get('lifecycle_status'),
            observed_mfe_pct=c.get('mfe_pct'),observed_mae_pct=c.get('mae_pct'),
            independent_quote_mfe_pct=max([0]+[v for t,v in returns]),independent_quote_mae_pct=min([0]+[v for t,v in returns]),
            first_plus_one_ist=local(first_one),first_protection_recorded_ist=local(c.get('first_protection_time')),
            protection_reached=bool(c.get('profit_protection_reached')),sampled_quotes=len(path),families=c.get('families'),
            entry_groups=c.get('assessment',{}).get('groups'),volume_ratio=num(entry_row.get('vo 20 sma - v/smar')),
            executed_ratio=num(entry_row.get('5m buy/sell qty ratio')),rsi_daily=num(entry_row.get('rsi')),
            catalyst=c.get('layers',{}).get('catalyst',{}).get('status'),
            outcome='POSITIVE EXIT' if book is not None and book>0 else 'NEGATIVE EXIT' if book is not None and book<0 else 'FLAT EXIT' if book==0 else 'UNRESOLVED'))
    for (h,side),cs in summaries.items():
        version_stats.append(dict(version=configs[h]['version'],hash=h,side=side,first_call_ist=local(cs[0]['entry_time']),last_call_ist=local(cs[-1]['entry_time']),**call_stats(cs)))

    print('Auditing version-specific evaluations', flush=True)
    evaluation = {}; mover_evals = collections.defaultdict(lambda:collections.defaultdict(list))
    outcome_rows = {}
    for side,filename in [('long','🏆 TOP GAINER DETECTOR.csv'),('short','🔻 TOP LOSER DETECTOR.csv')]:
        rs = [r for r in read_csv(folder/filename) if num(r.get('% change')) is not None]
        outcome_rows[side] = sorted(rs,key=lambda r:num(r['% change']),reverse=side=='long')[:10]
    mover_symbols = {r['symbol'] for rs in outcome_rows.values() for r in rs}
    early_audit = collections.Counter()
    from evidence_budget import assert_poll_complete,session_of  # counts rows as polls: refuse deduplicated sessions
    assert_poll_complete(db,'architecture_evaluations',session_of(start),session_of(end))
    for obs,h,side,sym,raw in db.execute('SELECT observed,hash,side,symbol,payload FROM architecture_evaluations WHERE observed>=? AND observed<=? ORDER BY observed',(start,end)):
        p = json.loads(raw); a = p.get('assessment',{}); gs = a.get('groups',{}); cfg = configs.get(h,{})
        s = evaluation.setdefault(h,dict(version=cfg.get('version',h),hash=h,first=obs,last=obs,n=0,counts=collections.Counter(),symbols=set(),core_symbols=set(),coverage_core_symbols=set()))
        s['last'] = obs; s['n'] += 1; s['symbols'].add((side,sym)); ct = s['counts']
        ct['coverage_unknown'] += not a.get('alert_coverage',{}).get('complete',False)
        ct['dashboard_ltp_missing'] += num(p.get('technical',{}).get('ltp')) is None
        ct['structure_missing'] += gs.get('STRUCTURE')=='NOT AVAILABLE'
        ct['structure_fail'] += gs.get('STRUCTURE')=='FAIL'
        ct['confirmed'] += bool(a.get('confirmed'))
        ct['modern_failed'] += bool(a.get('modern_gates',{}).get('failed'))
        core = gs.get('STRUCTURE')=='PASS' and sum(gs.get(k)=='PASS' for k in ('MOMENTUM','FLOW','PARTICIPATION'))>=2 and a.get('classification')!='REJECT'
        ct['core_pass'] += core
        ct['core_pass_but_coverage_unknown'] += core and not a.get('alert_coverage',{}).get('complete',False)
        row=p.get('technical',{});price=num(row.get('ltp'));sign=1 if side=='long' else -1
        early=dt(obs).astimezone(IST).strftime('%H:%M')<'09:30'
        stop=num(row.get('5m low' if side=='long' else '5m high')) if early else None
        vwap,atr=num(row.get('15m vwap')),num(row.get('15m avg true range'))
        limits=cfg.get('architecture',{})
        if not early and vwap is not None and atr is not None and atr>0:
            stop=vwap-sign*atr*(limits.get('zone_atr_multiple',.3)+limits.get('stop_atr_multiple',1.5))
        anchor=num(row.get(('5m high' if side=='long' else '5m low') if early else ('prev 15m high' if side=='long' else 'prev 15m low')))
        risk=sign*(price-stop) if price is not None and stop is not None else None
        safe=bool(price and price>0 and stop is not None and stop>0 and risk is not None and 0<risk/price*100<=limits.get('maximum_stop_distance_pct',2) and anchor and anchor>0 and max(0,sign*(price/anchor-1)*100)<=limits.get('maximum_trigger_extension_pct',2))
        coverage=bool(a.get('alert_coverage',{}).get('complete'))
        usable=not p.get('quote_stale',True)
        age=(dt(obs)-dt(p['latest_confluence'])).total_seconds()/60 if p.get('latest_confluence') else None
        age_max=cfg.get('alert_first',{}).get('maximum_entry_confluence_age_minutes')
        age_ok=age is not None and (age_max is None or age<=age_max)
        ct['core_coverage_quote_pass'] += core and coverage and usable
        ct['core_coverage_quote_safe_pass'] += core and coverage and usable and safe
        ct['core_coverage_quote_safety_fail'] += core and coverage and usable and not safe
        ct['confirmed_coverage_quote_safe_age_before_cutoff'] += bool(a.get('confirmed')) and coverage and usable and safe and age_ok and dt(obs).astimezone(IST).strftime('%H:%M')<cfg.get(side,{}).get('last_new_call_ist','14:00')
        if core:s['core_symbols'].add((side,sym))
        if core and a.get('alert_coverage',{}).get('complete'):s['coverage_core_symbols'].add((side,sym))
        if dt(obs).astimezone(IST).strftime('%H:%M')<'09:30':
            early_audit['evaluations'] += 1
            early_audit['daily_vwap_only'] += a.get('structure_fields')==['vwap']
            early_audit['core_pass'] += core
            early_audit['core_pass_coverage_unknown'] += core and not a.get('alert_coverage',{}).get('complete',False)
        if sym in mover_symbols:
            xs = mover_evals[(side,sym)][h]
            if not xs or (a.get('confirmed') and not any(x['confirmed'] for x in xs)):
                xs.append(dict(time=obs,confirmed=bool(a.get('confirmed')),classification=a.get('classification'),groups=gs,
                    coverage_complete=a.get('alert_coverage',{}).get('complete'),quote_stale=p.get('quote_stale'),
                    reason=a.get('reason'),modern_failed=a.get('modern_gates',{}).get('failed'),ltp=num(p.get('technical',{}).get('ltp'))))
    evaluation_rows=[]
    for h,s in evaluation.items():
        evaluation_rows.append(dict(version=s['version'],hash=h,first_ist=local(s['first']),last_ist=local(s['last']),records=s['n'],
            unique_side_symbols=len(s['symbols']),unique_core_pass_symbols=len(s['core_symbols']),unique_core_and_coverage_pass_symbols=len(s['coverage_core_symbols']),**dict(s['counts'])))

    baseline = collections.defaultdict(dict)
    for sym,f,t,seen in db.execute('SELECT symbol,family,triggered,first_captured FROM captured_alert_baseline WHERE session=?',(day,)):
        baseline[(sym,bucket_end(t))][f] = seen
    def available(side,sym,b):
        fs = baseline.get((sym,b['time']),{}); times=sorted(fs[f] for f in (BULL if side=='long' else BEAR) if f in fs)
        options = [times[1]] if len(times)>=2 else []
        if side=='short' and times and 'TOP LOSER DETECTOR' in fs:
            options.append(max(times[0],fs['TOP LOSER DETECTOR']))
        return min(options) if options else None
    movers = []
    for side,rs in outcome_rows.items():
        for rank,r in enumerate(rs,1):
            sym=r['symbol']; q=num(r.get('ltp')); obs=clean_quotes.get(sym,[])
            bs=overlap.get((side,sym),[]); good=[b for b in bs if not b['visible_conflict']]
            b=good[0] if good else None
            availability=available(side,sym,b) if b else None
            # Proxy must follow both trigger and DB discovery availability, and be <=3m from trigger.
            proxy=next((o for o in obs if b and dt(o['time'])>=max(dt(b['time']),dt(availability) if availability else dt(b['time'])) and (dt(o['time'])-dt(b['time'])).total_seconds()<=180),None)
            matched=[c for c in calls if c['symbol']==sym and c['side']==side];call=matched[0] if matched else None
            sign=1 if side=='long' else -1
            alerts_for_symbol=[t for (f,t),x in alert_rows.items() if sym in x['symbols']]
            movers.append(dict(rank=rank,side=side,symbol=sym,session_change_pct=num(r['% change']),endpoint_ltp=q,raw_endpoint_time=r.get('date'),
                quarantine='RIGHTS-ENTITLEMENT / VERIFY SECURITY MASTER' if sym.endswith('-RE') else 'Corporate-action status UNKNOWN; not independently cleared',
                first_alert_ist=local(min(alerts_for_symbol)) if alerts_for_symbol else 'UNKNOWN',first_visible_overlap_ist=local(bs[0]['time']) if bs else 'UNKNOWN',
                first_nonconflicting_visible_overlap_ist=local(b['time']) if b else 'UNKNOWN',primary_families=b['primary'] if b else [],support_path=b['support_path'] if b else None,
                first_capture_of_overlap_ist=local(availability),first_dashboard_ist=local(obs[0]['time']) if obs else 'UNKNOWN',first_dashboard_ltp=obs[0]['ltp'] if obs else None,
                observation_to_endpoint_directional_pct=sign*(q/obs[0]['ltp']-1)*100 if q and obs else None,
                overlap_quote_proxy_ist=local(proxy['time']) if proxy else 'UNKNOWN',overlap_quote_proxy=proxy['ltp'] if proxy else None,
                proxy_to_endpoint_directional_pct=sign*(q/proxy['ltp']-1)*100 if q and proxy else None,
                actual_call_ist=local(call['entry_time']) if call else 'NONE',actual_call_entry=call['entry_ltp'] if call else None,
                actual_call_to_endpoint_pct=sign*(q/call['entry_ltp']-1)*100 if q and call else None,
                saved_evaluations_by_hash=dict(mover_evals.get((side,sym),{}))))
    print('Summarizing historical and same-session Rule Lab',flush=True)
    lab_cfg={h:json.loads(raw) for h,raw in db.execute('SELECT hash,config_json FROM lab_config')}
    labs=collections.defaultdict(list); historical=collections.defaultdict(list)
    for session,h,raw in db.execute('SELECT session,hash,payload FROM lab_trials'):
        p=json.loads(raw);p['_session']=session;historical[h].append(p)
        if session==day:labs[h].append(p)
    def lab_summary(groups):
        result=[]
        for h,ls in groups.items():
            closed=[p for p in ls if p.get('state') not in (None,'','OPEN') and num(p.get('result_pct')) is not None]
            rets=[num(p['result_pct']) for p in closed]
            result.append(dict(name=lab_cfg.get(h,{}).get('name',h),hash=h,sessions=len({p['_session'] for p in ls}),n=len(ls),closed=len(closed),unresolved=len(ls)-len(closed),
                positive=sum(x>0 for x in rets),negative=sum(x<0 for x in rets),flat=sum(x==0 for x in rets),
                closed_positive_pct=100*sum(x>0 for x in rets)/len(rets) if rets else None,mean_closed_pct=avg(rets),median_closed_pct=med(rets),
                stale=sum(bool(p.get('stale')) for p in ls),protection=sum(bool(p.get('profit_protection_reached')) for p in ls)))
        return sorted(result,key=lambda r:r['name'])
    patterns=collections.defaultdict(list)
    for c in calls:
        patterns[(c['rules_version'],c['side'],' + '.join(sorted(c.get('families',[]))))].append(c)
    pattern_rows=[dict(version=v,side=s,families=f,**call_stats(cs)) for (v,s,f),cs in patterns.items()]
    result=dict(session=day,generated_at_ist=datetime.now(IST).isoformat(),active_version=active['version'],active_rules_sha256=active_hash,
        database_read_only=True,live_rules_changed=False,manifest=manifest,capture=capture,alert_exports=export_audit,
        alert_union=dict(unique_family_timestamp_rows=len(alert_rows),timestamp_buckets=len(exported_buckets),first_ist=local(exported_buckets[0]),last_ist=local(exported_buckets[-1]),
            declared_occurrences=unique_declared,enumerated_occurrences=unique_listed,enumeration_pct=100*unique_listed/unique_declared if unique_declared else None,
            early_0920_visible_overlap_symbols=early_overlap,early_0920_without_visible_opposing_conflict=early_unopposed),scanner_exports=scanner_audit,endpoint_conflicts=endpoint_conflicts,
        early_evaluation_audit=dict(early_audit),evaluation_versions=evaluation_rows,version_side_results=version_stats,overall=call_stats(calls),
        call_details=call_details,outcome_labels=movers,pattern_results=pattern_rows,rule_lab_today=lab_summary(labs),rule_lab_history=lab_summary(historical),
        primary_sources=[dict(url='https://chartink.com/articles/scanner/trade-and-order-book-data-now-avaliable/',finding='Order quantities are orders received over a timeframe; they are not broker market depth or executed trade quantities. Buyer-initiated average quantity is average trade size.'),
                         dict(url='https://chartink.com/articles/backtest/bactesting-faq/',finding='Mixed timeframe backtests can change while the higher timeframe candle forms.')],
        limitations=['Export alerts enumerate only listed symbols; missing membership stays UNKNOWN.',
            'Five-minute alert alignment does not prove every dashboard column is a completed candle.',
            'Endpoint scanner CSVs are capped samples with raw 3:29 time interpreted as 15:29 within the NSE session; they are not full NSE rankings or official closing auction prices.',
            'Observed exits and MFE/MAE are gross snapshot measurements; costs, executable fills, hidden extrema and stop crossings are unknown.',
            'No continuous quotes after scanner disappearance; missing final quotes do not become a win, loss or valid overnight hold.',
            'No exhaustive corporate-action/security-master clearance; rights-entitlement label is quarantined.',
            'Code and rule versions changed intraday; this is not a clean one-rule day.',
            'Evaluation counts are repeated assessments of correlated candidates; they are not trade counts.'])
    for p in (ROOT/'rules.json', ROOT/'alert_first_strategy.py', ROOT/'architecture_strategy.py', ROOT/'quanttrade_playwright.py', ROOT/'ASTRA_PERSONAL_EOD_PROMPT.md'):
        result.setdefault('code_manifest',[]).append(dict(file=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest()))
    add_withdrawn_archive(result)
    assert hashlib.sha256(active_path.read_bytes()).hexdigest()==active_hash,'Active rules changed during audit'
    db.rollback();db.close()
    (out/'evidence.json').write_text(json.dumps(result,indent=2,allow_nan=False))
    for name,rows in [('calls',call_details),('top10_labels',movers),('versions',evaluation_rows),('lab_today',result['rule_lab_today'])]:
        if not rows:continue
        with (out/(name+'.csv')).open('w',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader()
            for row in rows:writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in row.items()})
    print(json.dumps({k:result[k] for k in ('session','overall','early_evaluation_audit','version_side_results','evaluation_versions','alert_union')},indent=2))
    print(out/'evidence.json')


if __name__=='__main__':
    main()
