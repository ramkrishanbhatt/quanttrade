"""Versioned interpretation of the user's supplied confluence architecture.

Snapshot research only. The strategy never submits an order. Formula choices
missing from the source brief are explicit in rules.json and implementation RFC.
"""
import hashlib
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from research_policy import number, session_valid
from strategy_layers import columns,catalyst,captured_news
from grouped_scoring import score as group_score
from evidence_budget import log_derived
from captured_streams import alerts

IST=ZoneInfo('Asia/Kolkata')

def evaluate(row, families, side, config, sequence, observed,articles=None):
    """Pure admission evaluation; no persistence and no fabricated missing fields."""
    policy=config['architecture']; gate=config[side]['confluence']
    universe=config.get('universe',{})
    symbol=row.get('symbol','')
    if symbol in universe.get('excluded_symbols',[]) or any(re.search(p,symbol) for p in universe.get('excluded_patterns',[])):
        return None,'NON_STOCK_INSTRUMENT_EXCLUDED'
    families=set(families)
    scored=group_score(row,families,side,config)
    mandatory=set(gate['all']); alternatives=set(gate['any'])
    matched=sorted(families & (mandatory | alternatives | set(gate['boosters'])))
    if not mandatory.issubset(families):return None,'MANDATORY_VOLUME_BLAST_MISSING'
    if not alternatives.intersection(families):return None,'DIRECTIONAL_ALTERNATIVE_MISSING'
    if families.intersection(config[side].get('hard_conflict_families',[])):return None,'OPPOSING_EXIT_SCANNER'
    layer2=columns(row,side,config['column_filter']) if config.get('column_filter') else {'passed':True,'checks':{},'fundamental':'UNKNOWN'}
    if not layer2['passed']:return None,'COLUMN_FILTER: '+', '.join(layer2['failed'])
    if scored and not scored['passed']:return None,'REQUIRED_GROUPS: '+', '.join(scored['required_failed'])
    layer3=catalyst(row.get('symbol',''),side,articles or [],observed,config['catalyst_filter']) if config.get('catalyst_filter') else {'passed':True,'status':'UNKNOWN','articles':[]}
    if not layer3['passed']:return None,'CONTRARY_MATERIAL_NEWS'
    n=len(matched)
    if n<2 and not scored:return None,'CONFLUENCE_BELOW_TWO'
    grade,tier,score=(1,'DIAMOND',min(100,85+5*(n-4))) if n>=4 else (2,'EMERALD',70) if n==3 else (3,'BRONZE',50)
    if scored:
        score=scored['score'];spec=config['grouped_scoring']
        grade,tier=(1,'DIAMOND') if scored['groups_won']>=spec['diamond_minimum_groups'] and score>=spec['diamond_minimum_score'] else (2,'EMERALD')
    now=datetime.fromisoformat(observed)
    relevant=[x for x in sequence if x['family'] in mandatory|alternatives and x['observed_at']<=observed]
    if not relevant:return None,'FIRST_OBSERVATION_UNAVAILABLE'
    first=min(x['observed_at'] for x in relevant)
    age=(now-datetime.fromisoformat(first)).total_seconds()/60
    if age<0:return None,'INVALID_SEQUENCE_TIME'
    if age>policy['maximum_age_minutes']:return None,'OPPORTUNITY_OLDER_THAN_90_MINUTES'
    get=lambda field:number(row.get(field))
    quote=get('ltp'); vwap=get(policy['vwap_field']);atr=get(policy['atr_field'])
    anchor=get(policy['resistance_field'] if side=='long' else policy['support_field'])
    if any(v is None or v<=0 for v in (quote,vwap,atr,anchor)):return None,'PRICE_VWAP_ATR_OR_TRIGGER_MISSING'
    sign=1 if side=='long' else -1
    if side=='long':
        low=vwap-atr*policy['zone_atr_multiple'];high=anchor
        stop=low-atr*policy['stop_atr_multiple']
    else:
        low=anchor;high=vwap+atr*policy['zone_atr_multiple']
        stop=high+atr*policy['stop_atr_multiple']
    if low<=0 or high<low:return None,'INVERTED_ENTRY_ZONE'
    # A quote may pass the favorable edge within the user's 2% chase limit.
    if (side=='long' and quote<low) or (side=='short' and quote>high):return None,'QUOTE_BEFORE_ENTRY_ZONE'
    risk=sign*(quote-stop)
    if stop<=0 or not 0<100*risk/quote<=policy['maximum_stop_distance_pct']:return None,'INVALID_OR_EXCESSIVE_STOP_DISTANCE'
    extension=max(0,sign*(quote/anchor-1)*100)
    if extension>policy['maximum_trigger_extension_pct']:return None,'TRIGGER_EXTENSION_EXCEEDED'
    buy,sell=get('5m buy qty'),get('5m sell qty')
    ratio=buy/sell if buy is not None and buy>=0 and sell is not None and sell>0 else None
    return dict(grade=grade,tier=tier,rank_score=score,families=matched,group_scoring=scored,
        entry_ltp=quote,entry_range_low=low,entry_range_high=high,initial_stop=stop,
        target1=quote+sign*risk*policy['target_r_multiples'][0],
        target2=quote+sign*risk*policy['target_r_multiples'][1],
        risk_per_share=risk,risk_pct=100*risk/quote,extension_pct=extension,
        opportunity_age_minutes=round(age,2),age_label='EARLY VALID' if age<30 else 'VALID',
        discovery_time=first,sequence=sorted(sequence,key=lambda x:(x['observed_at'],x['family'])),
        executed_flow_ratio=ratio,buy_qty=buy,sell_qty=sell,
        quantity=get('daily buy avg qty'),quantity_basis='Exact captured daily buy avg qty',
        evidence_note='Snapshot reference; per-widget completed bars unverified',
        strategy_name='Volume-confirmed '+('long confluence' if side=='long' else 'short confluence'),
        rules_version=config['version'],layers={'core':{'passed':True,'families':matched},'columns':layer2,'catalyst':layer3}),None

def _bar_start(observed, minutes, lag_seconds):
    """Start of the bar that contained the (lag-adjusted) capture instant, as an aware datetime."""
    t=datetime.fromisoformat(observed).astimezone(IST)-timedelta(seconds=lag_seconds)
    t=t.replace(second=0,microsecond=0)
    return t-timedelta(minutes=t.minute%minutes)

def wick_extremes(row, observed, entry_time, policy):
    """High/low evidence from *forming* 1m / 5m bars that began at or after entry.

    Verified on 2026-10-15 data: ``5m close`` equals LTP in 100% of mid-session rows, i.e. the 5m/1m
    columns describe the bar still forming at capture time. A bar whose start precedes entry is
    ignored entirely (its wick may predate the order). Returns dict(high,low,open,bars) or None.
    """
    from research_policy import number as num
    lag=policy.get('wick_capture_lag_seconds',60);entry=datetime.fromisoformat(entry_time).astimezone(IST)
    highs=[];lows=[];opens=[];used=[]
    for minutes,tag in ((1,'1m'),(5,'5m')):
        start=_bar_start(observed,minutes,lag)
        if start<entry:continue
        h,l,o=num(row.get(tag+' high')),num(row.get(tag+' low')),num(row.get(tag+' open'))
        if h is None or l is None or h<=0 or l<=0 or h<l:continue
        highs.append(h);lows.append(l);used.append(tag)
        if o:opens.append(o)
    if not used:return None
    return dict(high=max(highs),low=min(lows),open=opens[0] if opens else None,bars=used)

def advance(call, quote, observed, row, families, policy):
    """First exit freezes. Check prior stop before tightening, even off-scanner.

    With ``policy['wick_exits']`` (v20+) stop / T1 / T2 are also tested against bar High/Low (limit and stop
    orders trigger on wicks). Same-snapshot stop+T2 is AMBIGUOUS and resolved against the trade. Returns are
    simulated touches, never fills.
    """
    c=dict(call);c['trailing_history']=list(call.get('trailing_history',[])); q=number(quote)
    sign=1 if c['side']=='long' else -1
    deadline=datetime.fromisoformat(observed).astimezone(IST).strftime('%H:%M')>=policy['time_exit_ist']
    if q is None or q<=0:
        c['quote_stale']=True
        if not c.get('return_frozen'):
            if deadline and policy.get('wick_exits'):
                # Time exit with no usable quote is an explicit pending state, never a priced exit.
                c['lifecycle_status']='EXIT PENDING — NO QUOTE AT TIME EXIT'
                c.setdefault('exit_pending_since',observed)
            else:c['lifecycle_status']='DATA STALE — REVIEW'
        return c
    previous=c.get('last_observed_capture')
    if previous and observed<=previous:return c
    c.update(ltp=q,last_observed_capture=observed,quote_stale=False)
    gain=sign*(q/c['entry_ltp']-1)*100
    c['market_since_entry_pct']=gain
    if c.get('return_frozen'):
        c['after_exit_pct']=sign*(q/c['exit_signal_ltp']-1)*100
        return c
    c['mfe_pct']=max(c.get('mfe_pct',0),gain);c['mae_pct']=min(c.get('mae_pct',0),gain)
    wick=wick_extremes(row or {},observed,c['entry_time'],policy) if policy.get('wick_exits') and c.get('entry_time') else None
    if wick:
        favourable=wick['high'] if sign==1 else wick['low'];adverse=wick['low'] if sign==1 else wick['high']
        c['mfe_wick_pct']=max(c.get('mfe_wick_pct',0),sign*(favourable/c['entry_ltp']-1)*100)
        c['mae_wick_pct']=min(c.get('mae_wick_pct',0),sign*(adverse/c['entry_ltp']-1)*100)
        c['wick_bars_used']=wick['bars']
    t1=c.get('target1');t2=c.get('target2')
    def reached(level,price_extreme):return level is not None and ((price_extreme>=level) if sign==1 else (price_extreme<=level))
    if policy.get('wick_exits') and t1 is not None and not c.get('t1_touched_time'):
        if reached(t1,q) or (wick and reached(t1,wick['high'] if sign==1 else wick['low'])):
            c['t1_touched_time']=observed;c['t1_touch_source']='LTP' if reached(t1,q) else 'BAR HIGH/LOW'
            c['profit_protection_reached']=True;c.setdefault('first_protection_time',observed)
    if c['mfe_pct']>=policy['profit_protection_pct']:
        c['profit_protection_reached']=True
        c.setdefault('first_protection_time',observed)
    stop=c['trailing_stop']
    # The stop only exists since it was last set: a wick from a bar that began before then may predate it.
    stop_since=c['trailing_history'][-1]['observed_at_utc'] if c['trailing_history'] else c.get('entry_time')
    stop_wick=wick_extremes(row or {},observed,stop_since,policy) if wick and stop_since else None
    ltp_stop_hit=sign*(q-stop)<=0
    bar_stop_hit=bool(stop_wick) and ((stop_wick['low']<=stop) if sign==1 else (stop_wick['high']>=stop))
    hit=ltp_stop_hit or bar_stop_hit
    t2_hit=policy.get('wick_exits') and (reached(t2,q) or (bool(wick) and reached(t2,wick['high'] if sign==1 else wick['low'])))
    if policy.get('liquidate_at_t2') is False:t2_hit=False  # C1 trend exit (freeze 2026-10-22): T1/T2 are milestones only
    warning=bool(set(families)&set(c.get('exit_families',[])))
    if hit or t2_hit or warning or deadline:
        status=None;price=q;basis='OBSERVED EXIT SIGNAL — NOT A FILL'
        if policy.get('wick_exits') and (hit or t2_hit):
            slip=policy.get('stop_slippage_pct',0)/100
            if hit:
                gapped=stop_wick['open'] if stop_wick and stop_wick.get('open') is not None and sign*(stop_wick['open']-stop)<0 else None
                worst=[x for x in (stop,q if ltp_stop_hit else None,gapped) if x is not None]
                fill=min(worst) if sign==1 else max(worst)
                price=fill*(1-sign*slip)
                status='EXITED — TRAIL STOP'+(' (AMBIGUOUS WITH T2 — STOP ASSUMED FIRST)' if t2_hit else '')
                if t2_hit:c['ambiguous_same_snapshot']=True
            else:
                price=t2;status='EXITED — T2 TARGET'
            basis='SIMULATED WICK TOUCH — NOT A FILL' if bar_stop_hit or (t2_hit and not reached(t2,q)) else 'OBSERVED EXIT SIGNAL — NOT A FILL'
        exit_gain=sign*(price/c['entry_ltp']-1)*100
        c.update(return_frozen=True,gain_since_entry_pct=exit_gain,exit_signal_ltp=price,
            exit_signal_time=observed,after_exit_pct=sign*(q/price-1)*100,
            lifecycle_status=status or 'EXITED — '+('TRAIL STOP' if hit else 'SCANNER WARNING' if warning else 'TIME EXIT'),
            return_basis=basis,observed_ltp_at_exit=q)
        if wick:c['exit_bar_extremes']=wick
        c.pop('exit_pending_since',None) if deadline and not hit and not warning and not t2_hit else None
        return c
    candidates=[stop]
    # Reference uses the same explicit VWAP/ATR horizon as the initial model.
    vwap=number(row.get(policy['vwap_field']));atr=number(row.get(policy['atr_field']))
    if policy.get('trend_trail'):
        # C1 (freeze 2026-10-22): monotonic 1.0 x 15m ATR trail after 09:30, parent multiple before; 4-dp comparison
        from paper_bridge import trend_trail
        hhmm=datetime.fromisoformat(observed).astimezone(IST).strftime('%H:%M')
        new=trend_trail(stop,q,vwap,atr,sign,hhmm,policy)
        if c.get('profit_protection_reached') and sign*(q-c['entry_ltp'])>0 and sign*(round(c['entry_ltp'],4)-new)>0:new=round(c['entry_ltp'],4)
        if sign*(new-round(stop,4))>0:
            c['trailing_stop']=new
            c['trailing_history'].append(dict(observed_at_utc=observed,trail_stop=new))
        c.update(gain_since_entry_pct=gain,lifecycle_status='TRAIL SL' if c.get('profit_protection_reached') else 'ACTIVE',return_basis='LAST OBSERVED QUOTE')
        return c
    if vwap is not None and atr is not None and atr>0:
        proposed=vwap-sign*atr*(policy['zone_atr_multiple']+policy['stop_atr_multiple'])
        if proposed>0 and sign*(q-proposed)>0:candidates.append(proposed)
    if c.get('profit_protection_reached') and sign*(q-c['entry_ltp'])>0:candidates.append(c['entry_ltp'])
    tightened=max(candidates) if sign==1 else min(candidates)
    if tightened!=stop:
        c['trailing_stop']=tightened
        c['trailing_history'].append(dict(observed_at_utc=observed,trail_stop=tightened))
    c.update(gain_since_entry_pct=gain,lifecycle_status='TRAIL SL' if c.get('profit_protection_reached') and policy.get('wick_exits') else 'ACTIVE',return_basis='LAST OBSERVED QUOTE')
    return c

def run(db, widgets, observed, bucket, config, now=None, paper_sizer=None):
    """New version-specific tables; legacy call/exit tables are never modified."""
    session=datetime.fromisoformat(observed).astimezone(IST).date().isoformat()
    digest=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    db.execute('CREATE TABLE IF NOT EXISTS architecture_configs(hash TEXT PRIMARY KEY,config_json TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS architecture_calls(session TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT NOT NULL,PRIMARY KEY(session,hash,side,symbol))')
    db.execute('CREATE TABLE IF NOT EXISTS architecture_events(session TEXT,hash TEXT,side TEXT,symbol TEXT,observed TEXT,kind TEXT,payload TEXT NOT NULL,PRIMARY KEY(session,hash,side,symbol,observed,kind))')
    db.execute('CREATE TABLE IF NOT EXISTS architecture_evaluations(observed TEXT,hash TEXT,side TEXT,symbol TEXT,payload TEXT NOT NULL,PRIMARY KEY(observed,hash,side,symbol))')
    db.execute('INSERT OR IGNORE INTO architecture_configs VALUES(?,?)',(digest,json.dumps(config,sort_keys=True)))
    # Earliest captured occurrence of each family is a discovery time, not an alert.
    sequences={}
    articles=captured_news(db,observed)
    alert_baselines=alerts(db,observed,config) if config.get('grouped_scoring') else {}
    for symbol,family,t in db.execute('SELECT symbol,scanner_family,MIN(captured_at_utc) FROM dashboard_row_history WHERE captured_at_utc>=? AND captured_at_utc<=? GROUP BY symbol,scanner_family',(session+'T03:45:00+00:00',observed)):
        sequences.setdefault(symbol,[]).append(dict(family=family,observed_at=t))
    for symbol,events in alert_baselines.items():
        sequences.setdefault(symbol,[]).extend(events)
    valid=session_valid(observed,bucket,now)
    config_start=config.get('effective_from_session',session)
    valid=valid and session>=config_start
    local_time=datetime.fromisoformat(observed).astimezone(IST).strftime('%H:%M')
    calls={(a,b):json.loads(p) for a,b,p in db.execute('SELECT side,symbol,payload FROM architecture_calls WHERE session=? AND hash=?',(session,digest))}
    symbols={s for rows in widgets.values() for s in rows};diagnostics=[];fillable={}
    for side in ('long','short'):
        for symbol in sorted(symbols|{s for d,s in calls if d==side}):
            all_rows=[r[symbol] for r in widgets.values() if symbol in r]
            families=[f for f,rows in widgets.items() if symbol in rows]
            live_families=list(families)
            prices={number(r.get('ltp')) for r in all_rows}-{None}
            row=max(all_rows,key=lambda r:sum(number(v) is not None for v in r.values())) if all_rows else {}
            usable=valid and len(prices)==1
            q=next(iter(prices)) if usable else None
            key=(side,symbol);previous=calls.get(key)
            if previous:
                current=advance(previous,q,observed,row,families,config['architecture'])
                if q is not None and config.get('grouped_scoring'):
                    scoring_families=sorted(set(families)|{e['family'] for e in alert_baselines.get(symbol,[]) if e['recent']})
                    current['current_group_scoring']=group_score(row,scoring_families,side,config)
                    current['technical']=row
                    current['percent_change']=row.get('% change')
                    current['live_families']=families
                    if not current.get('return_frozen') and not current['current_group_scoring']['passed']:
                        current['lifecycle_status']='WATCH — REQUIRED GROUP WEAKENED'
                if current!=previous:
                    calls[key]=current
                    db.execute('UPDATE architecture_calls SET payload=? WHERE session=? AND hash=? AND side=? AND symbol=?',(json.dumps(current),session,digest,side,symbol))
                    db.execute('INSERT OR IGNORE INTO architecture_events VALUES(?,?,?,?,?,?,?)',(session,digest,side,symbol,observed,'EXIT' if current.get('return_frozen') and not previous.get('return_frozen') else 'OBSERVE',json.dumps(current)))
                continue
            if paper_sizer is not None:   # PAPER_LIQUIDITY_MAX_V1 reservation mode; round-2 S1: full admission first
                import paper_reservation
                st,handle=paper_reservation.peek(db,session,digest,side,symbol,observed,q)
                if st=='WAIT':
                    diagnostics.append(dict(symbol=symbol,side=side,reason='PAPER_ENTRY_RESERVED_AWAITING_SIZE_OR_LATER_CAPTURE',families=families));continue
                if st=='FILLABLE':fillable[key]=handle
            families=sorted(set(families)|{e['family'] for e in alert_baselines.get(symbol,[]) if e['recent']})
            row=dict(row,symbol=symbol)
            candidate,reason=evaluate(row,families,side,config,sequences.get(symbol,[]),observed,articles)
            if not usable:reason='STALE_SESSION_OR_QUOTE_CONFLICT'
            if local_time>=config[side]['last_new_call_ist']:reason='ADMISSION_WINDOW_CLOSED'
            diagnostics.append(dict(symbol=symbol,side=side,reason=reason or 'ENTRY_READY',families=families))
            evidence=dict(diagnostics[-1],group_scoring=group_score(row,families,side,config),columns=columns(row,side,config['column_filter']) if config.get('column_filter') else None,catalyst=catalyst(symbol,side,articles,observed,config['catalyst_filter']) if config.get('catalyst_filter') else None)
            log_derived(db,'architecture_evaluations',(observed,digest,side,symbol,json.dumps(evidence)),observed,digest,side,symbol,evidence)
            if reason or candidate is None:continue
            c=dict(candidate,symbol=symbol,side=side,session_date=session,config_hash=digest,
                ltp=q,percent_change=row.get('% change'),entry_time=observed,
                first_observed_capture=candidate['discovery_time'],last_observed_capture=observed,
                trailing_stop=candidate['initial_stop'],trailing_history=[dict(observed_at_utc=observed,trail_stop=candidate['initial_stop'])],
                gain_since_entry_pct=0,market_since_entry_pct=0,mfe_pct=0,mae_pct=0,
                quote_stale=False,return_frozen=False,profit_protection_reached=False,
                lifecycle_status='ENTRY READY',exit_families=config[side]['exit_families'],
                technical=row,entry_technical=dict(row),return_basis='LAST OBSERVED QUOTE',rule_set=candidate['tier'])
            c.update(alert_baseline=alert_baselines.get(symbol,[]),live_families=live_families,baseline_phase='ALERT DISCOVERED' if alert_baselines.get(symbol) else 'DASHBOARD DISCOVERED')
            if paper_sizer is not None:
                import paper_reservation
                c.setdefault('entry_ltp',q)
                if key in fillable:   # S1: this capture admits a new entry -> fill the reservation with its frozen quantity
                    filled,bad=paper_reservation.fill(db,session,digest,side,symbol,fillable.pop(key),c,q,observed,config.get('architecture',{}).get('maximum_stop_distance_pct'))
                    if filled:
                        calls[key]=filled
                        db.execute('INSERT OR IGNORE INTO architecture_calls VALUES(?,?,?,?,?)',(session,digest,side,symbol,json.dumps(filled)))
                        db.execute('INSERT OR IGNORE INTO architecture_events VALUES(?,?,?,?,?,?,?)',(session,digest,side,symbol,observed,'ENTRY',json.dumps(filled)))
                    else:diagnostics.append(dict(symbol=symbol,side=side,reason='PAPER_RESERVATION_REFUSED_AT_FILL',blockers=[bad],families=families))
                    continue
                paper_reservation.reserve(db,session,digest,side,symbol,observed,c)
                diagnostics.append(dict(symbol=symbol,side=side,reason='PAPER_ENTRY_RESERVED',families=families));continue
            calls[key]=c
            db.execute('INSERT OR IGNORE INTO architecture_calls VALUES(?,?,?,?,?)',(session,digest,side,symbol,json.dumps(c)))
            db.execute('INSERT OR IGNORE INTO architecture_events VALUES(?,?,?,?,?,?,?)',(session,digest,side,symbol,observed,'ENTRY',json.dumps(c)))
    if fillable:   # S1: reservations this capture's admission did not admit are REFUSED with the reason (never filled)
        import paper_reservation
        paper_reservation.settle(db,session,digest,fillable,diagnostics,observed)
    # A configuration reset must not strand positions from earlier versions.
    # Advance those existing calls with their own original management policy;
    # never admit new calls under an obsolete configuration.
    for old_hash,side,symbol,raw in db.execute('SELECT hash,side,symbol,payload FROM architecture_calls WHERE session=? AND hash<>?',(session,digest)).fetchall():
        saved=db.execute('SELECT config_json FROM architecture_configs WHERE hash=?',(old_hash,)).fetchone()
        if not saved:continue
        old_config=json.loads(saved[0]);old=json.loads(raw)
        all_rows=[rows[symbol] for rows in widgets.values() if symbol in rows]
        prices={number(r.get('ltp')) for r in all_rows}-{None}
        q=next(iter(prices)) if valid and len(prices)==1 else None
        row=max(all_rows,key=lambda r:sum(number(v) is not None for v in r.values())) if all_rows else {}
        families=[f for f,rows in widgets.items() if symbol in rows]
        current=advance(old,q,observed,row,families,old_config['architecture'])
        if current!=old:
            db.execute('UPDATE architecture_calls SET payload=? WHERE session=? AND hash=? AND side=? AND symbol=?',(json.dumps(current),session,old_hash,side,symbol))
            db.execute('INSERT OR IGNORE INTO architecture_events VALUES(?,?,?,?,?,?,?)',(session,old_hash,side,symbol,observed,'EXIT' if current.get('return_frozen') and not old.get('return_frozen') else 'OBSERVE',json.dumps(current)))
    return list(calls.values()),diagnostics,digest
