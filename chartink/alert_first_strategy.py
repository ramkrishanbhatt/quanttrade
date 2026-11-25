"""User V19.9 interpretation: alert-bucket discovery, live confirmation, no orders."""
import json,hashlib,math
from pathlib import Path
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from research_policy import number,session_valid
from captured_streams import alerts
from strategy_layers import catalyst,captured_news
from evidence_budget import log_derived
import cover_alert_veto
IST=ZoneInfo('Asia/Kolkata')

ALERT_MAX_AGE_SECONDS=180

def latest_alert_read(db, observed):
    """Latest alert snapshot at or before ``observed``; backward rowid walk (no time index)."""
    return db.execute("SELECT captured_at_utc,capture_metadata_json FROM browser_snapshots WHERE source='chartink_alerts' AND captured_at_utc<=? ORDER BY rowid DESC LIMIT 1",(observed,)).fetchone()

def history_coverage(db, observed, symbol=None, side=None, bucket=None, config=None, latest_read=None):
    """Absent opposing alerts are UNKNOWN unless coverage is verified for this candidate.

    Session level: the latest alert read must be fresh, for today's IST date,
    and gap-free since the session start. Candidate level: only the opposing
    families in the candidate's own bucket matter; a truncated symbol list in
    one of those families leaves absence UNKNOWN when it could flip the
    conflict decision. Truncation in unrelated families (e.g. Top Loser lists
    of 1,700+ symbols) no longer blocks every entry.
    """
    warnings=[];metadata={};captured=None
    columns={r[1] for r in db.execute('PRAGMA table_info(browser_snapshots)')}
    if 'capture_metadata_json' in columns:
        record=latest_read if latest_read is not None else latest_alert_read(db,observed)
        if record:
            captured=record[0]
            try:metadata=json.loads(record[1] or '{}')
            except (ValueError,TypeError):warnings.append('Invalid alert coverage metadata')
    day=datetime.fromisoformat(observed).astimezone(IST).date().isoformat()
    dated=bool(metadata.get('day_selected') and metadata.get('verified_date')==day)
    if metadata.get('reader'):
        gap_free=bool(metadata.get('continuity'))
    else:  # legacy single-pass reader metadata
        gap_free=bool(metadata.get('pagination_complete') and not metadata.get('source_capped') and not metadata.get('symbol_lists_truncated'))
    fresh=captured is not None and 0<=(datetime.fromisoformat(observed)-datetime.fromisoformat(captured)).total_seconds()<=ALERT_MAX_AGE_SECONDS
    if captured is not None and not fresh:warnings.append('Alert history read is stale (older than %d s)'%ALERT_MAX_AGE_SECONDS)
    warnings.extend(metadata.get('warnings',[]))
    complete=dated and gap_free and fresh
    hidden=[]
    if complete and symbol and side and bucket and config:
        policy=config['alert_first']
        opposing=set(policy['bearish_primary'] if side=='long' else policy['bullish_primary'])
        threshold=1 if side=='long' else 2  # mirrors the conflict rule in confluences()
        listed=set();truncated=set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='captured_alert_rows'").fetchone():
            marks=','.join('?'*len(opposing))
            for family,triggered,declared,enumerated,raw in db.execute('SELECT family,triggered,declared_count,enumerated_count,symbols_json FROM captured_alert_rows WHERE session=? AND first_captured<=? AND family IN ('+marks+')',(day,observed,*sorted(opposing))):
                if bucket_end(triggered).isoformat()!=bucket['bucket']:continue
                if symbol in json.loads(raw or '[]'):listed.add(family)
                elif declared is None or enumerated is None or enumerated<declared:truncated.add(family)
        hidden=sorted(truncated-listed)
        if len(listed)<threshold<=len(listed)+len(hidden):
            complete=False
            warnings.append('Opposing-alert absence UNKNOWN: truncated symbol list in '+', '.join(hidden))
    if not complete and not hidden:warnings.append('Opposing-alert absence UNKNOWN: alert history stale, wrong date or not gap-free; discovery remains watch-only')
    return dict(complete=complete,opposing_absence='VERIFIED' if complete else 'UNKNOWN',alert_captured_at=captured,truncated_opposing_families=hidden,warnings=list(dict.fromkeys(warnings)))

def excluded_instruments(config):
    """Symbols listed in the configured exchange security-master files (e.g. NSE ETF list)."""
    symbols=set()
    for name in config.get('universe',{}).get('security_master_exclusions',[]):
        path=Path(__file__).with_name(name)
        if path.exists():symbols.update(json.loads(path.read_text()).get('symbols',[]))
    return symbols

def early_cutoff(config):
    """Single source of truth for the pre-15m-indicator window (rules.json alert_first.ignore_15m_before_ist)."""
    return config.get('alert_first',{}).get('ignore_15m_before_ist','09:30')

def is_early(observed,config):
    return datetime.fromisoformat(observed).astimezone(IST).strftime('%H:%M')<early_cutoff(config)

def universe_excluded(symbol,config,master_excluded=frozenset()):
    """Cash-equity-only gate: explicit list, NSE ETF master, and name patterns (ETF, index, rights, warrants)."""
    import re
    u=config.get('universe',{})
    return symbol in u.get('excluded_symbols',[]) or symbol in master_excluded or any(re.search(p,symbol) for p in u.get('excluded_patterns',[]))

def liquidity(row,config):
    """PASS if daily volume >= minimum shares OR price*volume >= minimum turnover; missing data is NOT AVAILABLE."""
    cfg=config.get('universe',{}).get('liquidity')
    if not cfg or not cfg.get('enabled'):return 'PASS'
    vol,q=number(row.get(cfg.get('volume_field','daily volume'))),number(row.get('ltp'))
    if vol is None or q is None or vol<0 or q<=0:return 'NOT AVAILABLE'
    return 'PASS' if vol>=cfg['minimum_daily_volume_shares'] or q*vol>=cfg['minimum_turnover_rupees'] else 'FAIL'

def funnel_row(db,observed,digest,side,symbol,assessment,coverage,extra,blockers,config):
    """Persist every evaluated candidate's stage results so blockers can be audited and counted locally."""
    db.execute('CREATE TABLE IF NOT EXISTS admission_funnel(observed TEXT,hash TEXT,side TEXT,symbol TEXT,classification TEXT,groups_json TEXT,blockers_json TEXT,detail_json TEXT,PRIMARY KEY(observed,hash,side,symbol))')
    detail=dict(extra,coverage_complete=coverage.get('complete'),modern_failed=assessment.get('modern_gates',{}).get('failed'),version=config.get('version'))
    # Bounded: repeats of an unchanged decision and post-close polls are counted, not copied (evidence_budget, 2026-10-27).
    log_derived(db,'admission_funnel',(observed,digest,side,symbol,assessment.get('classification'),json.dumps(assessment.get('groups')),json.dumps(blockers),json.dumps(detail)),
        observed,digest,side,symbol,dict(classification=assessment.get('classification'),groups=assessment.get('groups'),blockers=blockers,detail=detail))

def bucket_end(t):
    t=datetime.fromisoformat(t).astimezone(IST)
    minute=t.replace(second=0,microsecond=0)
    extra=(5-minute.minute%5)%5
    if t.second or t.microsecond:extra=extra or 5
    return minute+timedelta(minutes=extra)

def credits(primary,policy):
    """Distinct confirmation credits. Families listed together in alert_first.correlated_credit_groups (shadow v20.2+:
    e.g. BREAKOUT + VOLUME BLAST, both volume-breakout scans) count once; without the key every family counts."""
    groups=policy.get('correlated_credit_groups') or []
    return {next((i for i,g in enumerate(groups) if f in g),f) for f in primary}

def confluences(events,side,config,observed):
    now=datetime.fromisoformat(observed);policy=config['alert_first'];bull=set(policy['bullish_primary']);bear=set(policy['bearish_primary']);by={}
    for e in events:
        end=bucket_end(e['observed_at'])
        if end>now or datetime.fromisoformat(e.get('first_captured',e['observed_at']))>now:continue
        by.setdefault(end.isoformat(),set()).add(e['family'])
    valid=[]
    for end,families in sorted(by.items()):
        primary=families&(bull if side=='long' else bear)
        supported=side=='short' and policy['allow_top_loser_support_path'] and bool(primary) and 'TOP LOSER DETECTOR' in families
        required=(policy.get('required_any_primary') or {}).get(side)
        if required and not (primary&set(required)):continue  # staged v20.3 shadows only: e.g. original technical IB must be present
        if len(credits(primary,policy))>=2 or supported:
            conflict=bool(families&bear) if side=='long' else len(families&bull)>=2
            valid.append(dict(bucket=end,families=sorted(families),primary=sorted(primary),primary_count=len(primary),support_path=supported and len(primary)<2,conflict=conflict))
    return valid

def modern_gates(row,side,config):
    """v19.12 confirmation gates. Pure and deterministic; missing data is NOT AVAILABLE, never PASS."""
    cfg=config.get('modern_gates')
    if not cfg or not cfg.get('enabled'):return dict(enabled=False,ok=True,gates={},required=[],failed=[])
    long=side=='long';sign=1 if long else -1;get=lambda k:number(row.get(k));g=cfg['gates']
    q,vwap,atr,open5=get('ltp'),get(cfg['vwap_field']),get(cfg['atr_field']),get('5m open')
    def tri(v):return 'NOT AVAILABLE' if v is None else 'PASS' if v else 'FAIL'
    out={}
    # VWAP pinch (coiled just on the trade side of VWAP) or reclaim (5m open on the wrong side, LTP now on the right side)
    if q is None or vwap is None or vwap<=0:out['VWAP_PINCH_RECLAIM']='NOT AVAILABLE'
    else:
        right=sign*(q-vwap)>0
        pinch=right and atr is not None and atr>0 and abs(q-vwap)<=g['VWAP_PINCH_RECLAIM']['pinch_atr_multiple']*atr
        reclaim=right and open5 is not None and sign*(open5-vwap)<=0
        out['VWAP_PINCH_RECLAIM']='PASS' if (pinch or reclaim) else 'FAIL'
    vol=get(cfg['volume_ratio_field']);out['VOLUME_SPIKE']=tri(None if vol is None or vol<0 else vol>g['VOLUME_SPIKE']['minimum_relative_volume'])
    rsi=get(cfg['rsi_field']);rg=g['RSI_MOMENTUM']
    if rsi is None or not 0<=rsi<=100:out['RSI_MOMENTUM']='NOT AVAILABLE'
    else:out['RSI_MOMENTUM']='PASS' if (rsi>rg['long_rsi_minimum'] if long else rsi<rg['short_rsi_maximum']) else 'FAIL'  # divergence path is NOT_IMPLEMENTED
    out['ORDER_BLOCK_LIQUIDITY_SWEEP']='NOT_IMPLEMENTED'
    required=list(cfg[side].get('required',[]));failed=[k for k in required if out.get(k)!='PASS']
    return dict(enabled=True,ok=not failed,gates=out,required=required,failed=failed,thresholds=dict(min_relative_volume=g['VOLUME_SPIKE']['minimum_relative_volume'],long_rsi_minimum=rg['long_rsi_minimum'],short_rsi_maximum=rg['short_rsi_maximum']),
                divergence='NOT_IMPLEMENTED',order_block_liquidity_sweep='NOT_IMPLEMENTED')

def evaluate(row,bucket,side,config,observed,visible_families=None):
    policy=config['alert_first'];get=lambda k:number(row.get(k));q=get('ltp');long=side=='long';sign=1 if long else -1
    early=is_early(observed,config)
    def group(values):return 'FAIL' if False in values else 'NOT AVAILABLE' if None in values else 'PASS'
    def compare(a,b,inclusive=False):
        if a is None or b is None or a<=0 or b<=0:return None
        return sign*(a-b)>=0 if inclusive else sign*(a-b)>0
    structure_fields=['vwap'] if early else ['vwap','15m vwap','15m supertrend(7,3)']
    strict=bool(policy.get('strict_layers'))
    if strict:structure_fields=['vwap'] if early else ['vwap','15m vwap']
    structure=group([compare(q,get(k)) for k in structure_fields])
    momentum=group([compare(get('5m close'),get('5m open'),True),compare(q,get('1m open'),True)])
    buy,sell=get('1m buy orders quantity'),get('1m sell order quantity')
    share=None if buy is None or sell is None or buy<0 or sell<0 or buy+sell<=0 else (buy if long else sell)/(buy+sell)
    flow='NOT AVAILABLE' if share is None else 'PASS' if share>=policy['minimum_directional_order_share'] else 'FAIL'
    ratio,volume=get('5m buy/sell qty ratio'),get('vo 20 sma - v/smar')
    family='VOLUME BLAST DETECTOR' if long else 'EXHAUSTION + SELLER DOMINANCE DETECTOR'
    cf=config.get('column_filter',{})
    if strict:  # Volume Blast / Exhaustion alert in the same completed bucket is the time-of-day-correct participation evidence
        participation_values=[family in bucket['families']]
    else:participation_values=[None if ratio is None or ratio<0 else ratio>=cf.get('long_minimum_ratio',1.3) if long else ratio<=cf.get('short_maximum_ratio',.7),None if volume is None or volume<0 else volume>=cf.get('long_participation_ratio',2),family in bucket['families']]
    participation='PASS' if True in participation_values else 'NOT AVAILABLE' if None in participation_values else 'FAIL'
    groups=dict(STRUCTURE=structure,MOMENTUM=momentum,FLOW=flow,PARTICIPATION=participation)
    primary=config['alert_first']['bullish_primary'] if long else config['alert_first']['bearish_primary']
    visible=set(visible_families or []);a='SCANNER GROUP A — FRESH WEEKLY BULL CROSS' in visible;b='SCANNER GROUP B — FRESH WEEKLY BEAR CROSS' in visible
    mast='MAST CONFLICT' if a and b else 'MAST BULLISH' if a else 'MAST BEARISH' if b else 'MAST NOT SHOWN'
    mast_conflict=mast=='MAST CONFLICT' or long and b or not long and a
    if structure=='FAIL' or bucket['conflict'] or mast_conflict:return dict(classification='REJECT',groups=groups,mast=mast,reason='VISIBLE_STRUCTURE_OR_DIRECTION_CONFLICT',structure_fields=structure_fields)
    passed=sum(groups[k]=='PASS' for k in ('MOMENTUM','FLOW','PARTICIPATION'))
    ratio_gate=None if ratio is None or ratio<0 else (ratio>=cf.get('long_minimum_ratio',1.3) if long else ratio<=cf.get('short_maximum_ratio',.7))
    groups['RATIO']='NOT AVAILABLE' if ratio_gate is None else 'PASS' if ratio_gate else 'FAIL'
    modern=modern_gates(row,side,config)
    confirmed_core=(structure=='PASS' and groups['RATIO']=='PASS' and participation=='PASS') if strict else structure=='PASS' and passed>=2  # v19.11 confirmation; used to keep OPEN calls (modern gates are entry-only)
    confirmed=confirmed_core and modern['ok']
    classification=('LONG DIAMOND' if long else 'SHORT DIAMOND — RESEARCH') if confirmed else ('LONG WATCHLIST DIAMOND' if long else 'SHORT WATCHLIST — RESEARCH')
    mast_bonus=5 if (long and a and not b) or (not long and b and not a) else 0
    score=min(100,(40 if structure=='PASS' else 0)+20*passed+mast_bonus)
    return dict(classification=classification,confirmed=confirmed,confirmed_core=confirmed_core,groups=groups,mast=mast,mast_bonus=mast_bonus,mast_entry_gate='PASS' if not mast_conflict else 'FAIL',order_share=share,order_flow_basis='Resting order quantity, NOT executed trades',structure_fields=structure_fields,early_15m_excluded=early,score=score,primary_count=bucket['primary_count'],primary_families=bucket['primary'],support_path=bucket['support_path'],strict_layers=strict,missing_group='CURRENT DASHBOARD CONFIRMATION NOT AVAILABLE' if 'NOT AVAILABLE' in groups.values() else 'None',reason='ENTRY_CONFIRMATION' if confirmed else 'WATCH_ONLY',modern_gates=modern,score_is_probability=False)

def exit_alert_step(call,q,observed,symbol_events,observed_capture=None):
    """Direction-specific exit alerts act immediately (not a badge). Applicable = family in the call's configured
    exit_families, Chartink trigger strictly after entry, first captured at/before this evaluation. The first applicable
    alert is recorded once (dedup); the exit books at the first usable quote observed at/after the alert was captured.
    No quote -> EXIT PENDING QUOTE with reason and time; never a backdated or invented price. Returns (call, handled)."""
    c=dict(call)
    if c.get('return_frozen') or not c.get('entry_time'):return c,False
    pending=c.get('exit_alert')
    # An earlier exit (e.g. time exit awaiting a quote) already fired; first exit wins.
    if not pending and str(c.get('lifecycle_status') or '').startswith('EXIT PENDING'):return c,False
    if not pending:
        fams=set(c.get('exit_families') or [])
        hits=sorted((e for e in symbol_events or [] if e.get('family') in fams and e.get('observed_at','')>c['entry_time']
                     and (e.get('first_captured') or e['observed_at'])<=observed),key=lambda e:(e['observed_at'],e.get('first_captured','')))
        if not hits:return c,False
        h=hits[0];pending=dict(family=h['family'],triggered=h['observed_at'],first_captured=h.get('first_captured'),processed_at=observed)
        c['exit_alert']=pending
    sign=1 if c['side']=='long' else -1
    if q is None or q<=0:
        c.update(lifecycle_status='EXIT PENDING QUOTE — EXIT ALERT '+pending['family'],exit_pending_since=c.get('exit_pending_since') or observed,
                 exit_pending_reason='Exit alert '+pending['family']+' triggered '+pending['triggered']+'; no usable post-alert quote yet',quote_stale=True)
        return c,True
    gain=sign*(q/c['entry_ltp']-1)*100
    c.update(return_frozen=True,ltp=q,gain_since_entry_pct=gain,market_since_entry_pct=gain,exit_signal_ltp=q,exit_signal_time=observed,after_exit_pct=0.0,
             lifecycle_status='EXITED — EXIT ALERT '+pending['family'],return_basis='FIRST OBSERVED POST-ALERT QUOTE — NOT A FILL',
             observed_ltp_at_exit=q,last_observed_capture=observed,quote_stale=False)
    c['exit_alert']=dict(pending,booked_at=observed,booked_price=q)
    c.pop('exit_pending_since',None);c.pop('exit_pending_reason',None)
    return c,True

def chronology_policy(config,observed):
    """BRIDGE-CHRONO-V1 (proposed 2026-11-18; OFF unless the config carries `price_chronology`, i.e. a new versioned
    config identity). Active only from its dated effective_from_session (IST capture date). Returns the policy or None."""
    pol=config.get('price_chronology')
    if not pol:return None
    if datetime.fromisoformat(observed).astimezone(IST).date().isoformat()<pol['effective_from_session']:return None
    return pol

def availability_utc(observed,bridged):
    """Earliest time the booked bridge price was actually available to this consumer: max(capture, trade, recv, fetch)."""
    ts=[datetime.fromisoformat(observed)]+[datetime.fromisoformat(bridged[k]) for k in ('ltt','recv','fetched_utc') if bridged.get(k)]
    return max(ts).astimezone(timezone.utc).isoformat()

def row_phase(observed,key):
    """BRIDGE-CHRONO-V1 row guard: phase of the row's capture instant from the repository's dated schedule and dated
    eligibility (session_phase). key None -> eligibility UNKNOWN -> treated as auction-eligible, reported."""
    import session_phase
    return session_phase.check(key,datetime.fromisoformat(observed),observed)

def run(db,widgets,observed,bucket_text,config,now=None,active_hashes=None,paper_sizer=None):
    """paper_sizer: None = legacy immediate entry. Not None = PAPER_LIQUIDITY_MAX_V1 reservation mode (paper_reservation):
    no capacity I/O here; reservations are sized after every version's run and fill at a LATER capture."""
    from architecture_strategy import advance
    day=datetime.fromisoformat(observed).astimezone(IST).date().isoformat();digest=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    db.execute('CREATE TABLE IF NOT EXISTS architecture_configs(hash TEXT PRIMARY KEY,config_json TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT NOT NULL,PRIMARY KEY(session,hash,side,symbol))')
    db.execute('CREATE TABLE IF NOT EXISTS architecture_events(session TEXT,hash TEXT,side TEXT,symbol TEXT,observed TEXT,kind TEXT,payload TEXT NOT NULL,PRIMARY KEY(session,hash,side,symbol,observed,kind))')
    db.execute('CREATE TABLE IF NOT EXISTS architecture_evaluations(observed TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT NOT NULL,PRIMARY KEY(observed,hash,side,symbol))')
    db.execute('CREATE TABLE IF NOT EXISTS alert_discoveries(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT,PRIMARY KEY(session,hash,side,symbol))')
    db.execute('INSERT OR IGNORE INTO architecture_configs VALUES(?,?)',(digest,json.dumps(config)))
    # COVER-ALERT-VETO-V1 only (key absent/disabled -> None, nothing below changes): fix visibility + one decision cutoff
    # now, while this connection holds the write transaction the INSERT above opened.
    cav_ctx=cover_alert_veto.establish(db,observed,config) if cover_alert_veto.policy(config) else None
    events=alerts(db,observed,config);news=captured_news(db,observed);valid=session_valid(observed,bucket_text,now)
    max_age=config['alert_first'].get('maximum_entry_confluence_age_minutes')
    master_excluded=excluded_instruments(config)
    alert_read=latest_alert_read(db,observed) if 'capture_metadata_json' in {r[1] for r in db.execute('PRAGMA table_info(browser_snapshots)')} else None
    calls={(s,y):json.loads(p) for s,y,p in db.execute('SELECT side,symbol,payload FROM architecture_calls WHERE session=? AND hash=?',(day,digest))}
    diagnostics=[];watch=[]
    bridge=None;chrono=chronology_policy(config,observed)
    if config.get('price_bridge'):   # C0/C1/C2 only (freeze 2026-10-22): Upstox execution-price service for OPEN/pending calls
        import paper_bridge
        bridge=paper_bridge.fetch([y for (s,y),cc in calls.items() if not cc.get('return_frozen')])
    regime_blocks={}
    if config.get('regime_gate'):   # C4 only (2026-10-23 user request): trade only WITH the market, Upstox as-of regime
        import paper_bridge
        reg=paper_bridge.regime()
        regime_blocks={sd:paper_bridge.regime_block(reg,config['regime_gate'],sd,observed) for sd in ('long','short')}
    fillable={}   # PAPER_LIQUIDITY_MAX_V1 only: reservations usable at this capture, pending this capture's admission
    for side in ('long','short'):
        symbols=set(events)|{y for s,y in calls if s==side}
        for symbol in sorted(symbols):
            if (side,symbol) not in calls and universe_excluded(symbol,config,master_excluded):
                funnel_row(db,observed,digest,side,symbol,dict(classification='EXCLUDED_UNIVERSE'),dict(complete=None),dict(universe_excluded=True),['UNIVERSE_EXCLUDED'],config)
                diagnostics.append(dict(symbol=symbol,side=side,reason='WATCH_ONLY_OR_DATA_RISK_WINDOW_UNAVAILABLE',blockers=['UNIVERSE_EXCLUDED'],families=[]));continue
            buckets=confluences(events.get(symbol,[]),side,config,observed)
            rows=[r[symbol] for r in widgets.values() if symbol in r];families=[f for f,r in widgets.items() if symbol in r]
            prices={number(r.get('ltp')) for r in rows}-{None};row=max(rows,key=lambda r:sum(number(v) is not None for v in r.values())) if rows else {}
            q=next(iter(prices)) if valid and len(prices)==1 else None
            key=(side,symbol)
            if key in calls:
                old=calls[key]
                bridged=None;rejection=None;row_rejection=None;row_ident=None
                if chrono and q is not None and not old.get('return_frozen'):
                    ok,ph,ident,why=row_phase(observed,((bridge or {}).get(symbol) or {}).get('instrument_key') or old.get('instrument_key'))
                    row_ident=dict(phase=ph,phase_identity=ident,basis='row capture instant')
                    if not ok:row_rejection='ROW CAPTURED '+why+' at '+observed;q=None
                if bridge is not None and q is None and not old.get('return_frozen'):
                    import paper_bridge,session_phase
                    bq,bridged=paper_bridge.eligible_price(bridge.get(symbol),observed,bridge.get('__fetched_utc',observed),config['price_bridge'].get('max_trade_age_s',60),session=session_phase.source() if chrono else None)
                    if bq is not None:q=bq
                    else:rejection=bridged;bridged=None
                c,handled=exit_alert_step(old,q,observed,events.get(symbol,[])) if old.get('exit_alert') else (old,False)
                if not handled:
                    c=advance(old,q,observed,row,families,config['architecture'])
                    c,handled=exit_alert_step(c,q,observed,events.get(symbol,[]))
                if buckets and q is not None and not handled and 'PENDING' not in str(c.get('lifecycle_status')):
                    c['current_assessment']=evaluate(row,buckets[-1],side,config,observed,families)
                    if not c.get('return_frozen') and not c['current_assessment'].get('confirmed_core',c['current_assessment'].get('confirmed')):
                        c['lifecycle_status']='WATCH — CURRENT CONFIRMATION WEAKENED'
                if bridge is not None and not (chrono and old.get('return_frozen')):   # policy: a frozen exit's provenance is never relabelled
                    c['price_source']='UPSTOX_BRIDGE' if bridged else ('CHARTINK_ROW' if rows else 'NONE')
                    if bridged:c['bridge_quote']=bridged
                if chrono and not old.get('return_frozen'):
                    c['price_chronology']=chrono['name']
                    if rejection and bridge is not None:c['bridge_rejection']=rejection
                    if row_rejection:c['price_rejection']=row_rejection
                    if row_ident and not row_rejection and not bridged and c.get('return_frozen'):c['price_phase']=row_ident
                    if bridged and c.get('return_frozen'):   # forward-only: book at actual availability; capture kept as provenance
                        avail=availability_utc(observed,bridged)
                        c.update(exit_capture_observed=observed,exit_signal_time=avail,exit_price_available_at=avail)
                        if (c.get('exit_alert') or {}).get('booked_at')==observed:c['exit_alert']=dict(c['exit_alert'],booked_at=avail,booked_capture=observed)
                    if bridged and c.get('first_protection_time')==observed and not old.get('first_protection_time'):
                        c['first_protection_time']=availability_utc(observed,bridged);c['first_protection_capture']=observed
                    if config.get('book_exit') and not c.get('return_frozen') and not c.get('exit_alert') and 'PENDING' not in str(c.get('lifecycle_status')) and c.get('entry_time'):
                        import paper_bridge
                        share,rec=paper_bridge.book_signal(bridge.get(symbol),side,bridge.get('__fetched_utc',observed),c['entry_time'],config['book_exit']['opposing_share_gt'],config['book_exit']['max_book_age_s'])
                        if share is not None:c['last_book_opposing_share']=round(share,4)
                        if rec:  # decision now; priced by exit_alert_step on the NEXT evaluation with a later price (causal)
                            c.update(exit_alert=rec,book_reversal_signal=rec,lifecycle_status='EXIT PENDING QUOTE — '+rec['family'],exit_pending_since=rec['processed_at'],
                                     exit_pending_reason='Book reversal decided at '+rec['processed_at']+'; booked at the next eligible observation')
                calls[key]=c
                db.execute('UPDATE architecture_calls SET payload=? WHERE session=? AND hash=? AND side=? AND symbol=?',(json.dumps(c),day,digest,side,symbol))
                if c!=old:db.execute('INSERT OR IGNORE INTO architecture_events VALUES(?,?,?,?,?,?,?)',(day,digest,side,symbol,observed,'EXIT' if c.get('return_frozen') and not old.get('return_frozen') else 'OBSERVE',json.dumps(c)))
                continue
            if paper_sizer is not None:   # round-2 S1: a usable reservation goes through this capture's FULL admission below
                import paper_reservation
                st,handle=paper_reservation.peek(db,day,digest,side,symbol,observed,q)
                if st=='WAIT':
                    diagnostics.append(dict(symbol=symbol,side=side,reason='PAPER_ENTRY_RESERVED_AWAITING_SIZE_OR_LATER_CAPTURE',blockers=[],families=[]));continue
                if st=='FILLABLE':fillable[key]=handle
            if not buckets:continue
            latest=buckets[-1];assessment=evaluate(row,latest,side,config,observed,families)
            coverage=history_coverage(db,observed,symbol,side,latest,config,alert_read)
            assessment['alert_coverage']=coverage
            state='PERSISTENT' if len(buckets)>1 else 'RETAINED' if datetime.fromisoformat(latest['bucket'])<datetime.fromisoformat(observed)-timedelta(minutes=5) and assessment['groups']['STRUCTURE']=='PASS' else 'NEW'
            discovery=dict(symbol=symbol,side=side,session_date=day,rules_version=config['version'],config_hash=digest,first_discovery=buckets[0]['bucket'],latest_confluence=latest['bucket'],confluence_times=[b['bucket'] for b in buckets],persistence_state=state,assessment=assessment,technical=row,ltp=number(row.get('ltp')),families=latest['primary'],supporting_families=[f for f in latest['families'] if f not in latest['primary']],tier=assessment['classification'],rank_score=assessment.get('score',0),lifecycle_status='WATCH — '+assessment['classification'],candidate_kind='WATCHLIST',quote_stale=q is None,entry_time=None,entry_ltp=None)
            db.execute('INSERT OR REPLACE INTO alert_discoveries VALUES(?,?,?,?,?)',(day,digest,side,symbol,json.dumps(discovery)))
            log_derived(db,'architecture_evaluations',(observed,digest,side,symbol,json.dumps(discovery)),observed,digest,side,symbol,discovery)
            reason=assessment['reason']
            if assessment['classification']=='REJECT':
                diagnostics.append(dict(symbol=symbol,side=side,reason=reason,families=latest['families']));continue
            # Reuse the unchanged universe/risk safeguards; never infer an entry.
            excluded=universe_excluded(symbol,config,master_excluded)
            early=is_early(observed,config)
            stop=number(row.get('5m low' if side=='long' else '5m high')) if early else None
            if not early:
                vwap,atr=number(row.get('15m vwap')),number(row.get('15m avg true range'))
                if vwap is not None and atr is not None and atr>0:stop=vwap-(1 if side=='long' else -1)*atr*(config['architecture']['zone_atr_multiple']+config['architecture']['stop_atr_multiple'])
            anchor=number(row.get(('5m high' if side=='long' else '5m low') if early else ('prev 15m high' if side=='long' else 'prev 15m low')))
            sign=1 if side=='long' else -1;risk=sign*(q-stop) if q is not None and stop is not None else None
            limits=config['architecture'];safe=risk is not None and q is not None and q>0 and stop>0 and 0<risk/q*100<=limits['maximum_stop_distance_pct'] and anchor is not None and anchor>0 and max(0,sign*(q/anchor-1)*100)<=limits['maximum_trigger_extension_pct']
            liq=liquidity(row,config)
            cover_veto=bool(config['alert_first'].get('cover_exit_veto')) and side=='short' and 'SHORT EXIT (COVER EXIT)' in set(families)|set(latest['families'])
            material=catalyst(symbol,side,news,observed,config['catalyst_filter'])
            blockers=[name for name,failed in (
                ('NOT_CONFIRMED',not assessment['confirmed']),
                ('MODERN_GATES_NOT_MET',bool(assessment.get('modern_gates',{}).get('failed'))),
                ('ALERT_COVERAGE_UNKNOWN',not coverage['complete']),
                ('QUOTE_STALE_OR_CONFLICTING',q is None),
                ('UNIVERSE_EXCLUDED',excluded),
                ('LIQUIDITY_INSUFFICIENT',liq!='PASS'),
                ('COVER_EXIT_ACTIVE',cover_veto),
                ('ENTRY_SAFETY',not safe),
                ('CONTRARY_CATALYST',not material['passed']),
                ('CONFLUENCE_TOO_OLD',max_age is not None and (datetime.fromisoformat(observed)-datetime.fromisoformat(latest['bucket'])).total_seconds()>max_age*60),
                ('AFTER_LAST_NEW_CALL_TIME',datetime.fromisoformat(observed).astimezone(IST).strftime('%H:%M')>=config[side]['last_new_call_ist']),
                ('BEFORE_FIRST_NEW_CALL_TIME',datetime.fromisoformat(observed).astimezone(IST).strftime('%H:%M')<config[side].get('first_new_call_ist','00:00'))) if failed]
            if regime_blocks.get(side):blockers.append(regime_blocks[side])
            extra=dict(liquidity=liq,universe_excluded=excluded,quote_ok=q is not None,entry_safe=bool(safe),cover_veto=cover_veto)
            if cav_ctx is not None and side=='short':   # additive gate: v20 blockers stay a prefix; at most one reason appended
                sources=[n for n,hit in (('DASHBOARD_WIDGET','SHORT EXIT (COVER EXIT)' in families),('CONFLUENCE_BUCKET','SHORT EXIT (COVER EXIT)' in latest['families'])) if hit]
                added,extra['cover_alert_veto_evidence']=cover_alert_veto.check(db,cav_ctx,symbol,config,observed,blockers,sources)
                if added:blockers.append(added)
            funnel_row(db,observed,digest,side,symbol,assessment,coverage,extra,blockers,config)
            if blockers:
                discovery['assessment']['entry_safety']='NOT AVAILABLE / BLOCKED' if not safe else 'PASS'
                discovery['assessment']['entry_blockers']=blockers;watch.append(discovery)
                discovery['tier']='LONG WATCHLIST DIAMOND' if side=='long' else 'SHORT WATCHLIST — RESEARCH'
                diagnostics.append(dict(symbol=symbol,side=side,reason='WATCH_ONLY_OR_DATA_RISK_WINDOW_UNAVAILABLE',blockers=blockers,families=latest['families']));continue
            c=dict(discovery,candidate_kind='CALL',grade=1,tier='DIAMOND',ltp=q,entry_ltp=q,entry_time=observed,entry_range_low=min(q,number(row.get('5m open')) or q),entry_range_high=max(q,number(row.get('5m open')) or q),initial_stop=stop,trailing_stop=stop,trailing_history=[dict(observed_at_utc=observed,trail_stop=stop)],target1=q+sign*risk*limits['target_r_multiples'][0],target2=q+sign*risk*limits['target_r_multiples'][1],gain_since_entry_pct=0,mfe_pct=0,mae_pct=0,quote_stale=False,return_frozen=False,profit_protection_reached=False,lifecycle_status='ENTRY READY',last_observed_capture=observed,entry_technical=dict(row),quantity=number(row.get('daily buy avg qty')),exit_families=config[side]['exit_families'],percent_change=row.get('% change'),sequence=events.get(symbol,[]),layers={'catalyst':material},risk_pct=risk/q*100)
            if paper_sizer is not None:   # sized mode: reserve; the call starts only at a later capture (R1)
                import paper_reservation
                if key in fillable:   # S1: every current gate passed at THIS capture -> fill with the frozen quantity
                    filled,bad=paper_reservation.fill(db,day,digest,side,symbol,fillable.pop(key),c,q,observed,config['architecture'].get('maximum_stop_distance_pct'))
                    if filled:
                        calls[key]=filled;db.execute('INSERT OR IGNORE INTO architecture_calls VALUES(?,?,?,?,?)',(day,digest,side,symbol,json.dumps(filled)));db.execute('INSERT OR IGNORE INTO architecture_events VALUES(?,?,?,?,?,?,?)',(day,digest,side,symbol,observed,'ENTRY',json.dumps(filled)))
                    else:diagnostics.append(dict(symbol=symbol,side=side,reason='PAPER_RESERVATION_REFUSED_AT_FILL',blockers=[bad],families=latest['families']))
                    continue
                paper_reservation.reserve(db,day,digest,side,symbol,observed,c)
                diagnostics.append(dict(symbol=symbol,side=side,reason='PAPER_ENTRY_RESERVED',blockers=[],families=latest['families']));continue
            calls[key]=c;db.execute('INSERT OR IGNORE INTO architecture_calls VALUES(?,?,?,?,?)',(day,digest,side,symbol,json.dumps(c)));db.execute('INSERT OR IGNORE INTO architecture_events VALUES(?,?,?,?,?,?,?)',(day,digest,side,symbol,observed,'ENTRY',json.dumps(c)))
    if fillable:   # S1: a reservation this capture's admission did not admit is REFUSED with its blockers (never filled)
        import paper_reservation
        paper_reservation.settle(db,day,digest,fillable,diagnostics,observed)
    # Existing-version calls retain their original lifecycle policy, with no
    # new entries or retrospective rule relabelling under obsolete versions.
    for old_hash,side,symbol,raw in db.execute('SELECT hash,side,symbol,payload FROM architecture_calls WHERE session=? AND hash<>?',(day,digest)).fetchall():
        # 2026-10-23 fix: a ledger that is ACTIVE this cycle is advanced only by its own run (own price bridge, book exit,
        # trail, regime). Without this, every other ledger's pass re-advanced it with Chartink-only prices and overwrote
        # bridged valuations as stale. Only retired configs are carried here.
        if active_hashes and old_hash in active_hashes:continue
        saved=db.execute('SELECT config_json FROM architecture_configs WHERE hash=?',(old_hash,)).fetchone()
        if not saved:continue
        old=json.loads(raw);old_config=json.loads(saved[0]);rows=[r[symbol] for r in widgets.values() if symbol in r];prices={number(r.get('ltp')) for r in rows}-{None}
        q=next(iter(prices)) if valid and len(prices)==1 else None;row=max(rows,key=len) if rows else {};families=[f for f,r in widgets.items() if symbol in r]
        current,handled=exit_alert_step(old,q,observed,events.get(symbol,[])) if old.get('exit_alert') else (old,False)
        if not handled:
            current=advance(old,q,observed,row,families,old_config['architecture'])
            current,_=exit_alert_step(current,q,observed,events.get(symbol,[]))
        if current!=old:
            db.execute('UPDATE architecture_calls SET payload=? WHERE session=? AND hash=? AND side=? AND symbol=?',(json.dumps(current),day,old_hash,side,symbol))
            db.execute('INSERT OR IGNORE INTO architecture_events VALUES(?,?,?,?,?,?,?)',(day,old_hash,side,symbol,observed,'EXIT' if current.get('return_frozen') and not old.get('return_frozen') else 'OBSERVE',json.dumps(current)))
    return list(calls.values()),diagnostics,digest,watch
