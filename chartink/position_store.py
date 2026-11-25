"""Server records for declared positions and immutable observed exits."""
import snapshot_store
import json,sqlite3,math
from datetime import datetime,timezone
from pathlib import Path

def connect(root):
    db=sqlite3.connect(str(Path(root)/'quanttrade_positions.sqlite3'),timeout=10)
    db.execute('CREATE TABLE IF NOT EXISTS positions(id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS exits(position_id TEXT PRIMARY KEY,observed_at TEXT NOT NULL,price REAL NOT NULL,pnl REAL NOT NULL,payload TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS paper_calls(id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
    return db

def daily_quantity(root,c,capture_time=None,prefer_capture=False):
    row=c.get('technical') or c.get('columns') or {}
    value=row.get('daily buy avg qty')
    if value is None or prefer_capture:
        with snapshot_store.connect(Path(root)/"quanttrade_evidence.sqlite3",readonly=True) as db:
            if capture_time:
                rows=db.execute('SELECT columns_json FROM dashboard_row_history WHERE symbol=? AND captured_at_utc=?',(c['symbol'],capture_time)).fetchall()
            else:
                t=db.execute('SELECT MAX(captured_at_utc) FROM dashboard_row_history WHERE symbol=? AND captured_at_utc>=? AND captured_at_utc<?',(c['symbol'],c['session_date']+'T00:00:00',c['session_date']+'T23:59:59')).fetchone()[0]
                rows=db.execute('SELECT columns_json FROM dashboard_row_history WHERE symbol=? AND captured_at_utc=?',(c['symbol'],t)).fetchall() if t else []
        normalized=[{k.lower():v for k,v in json.loads(r[0]).items()} for r in rows]
        if normalized:
            from research_policy import number
            quotes={number(r.get('ltp')) for r in normalized}-{None}
            if len(quotes)>1:raise ValueError('Captured widget prices conflict; select a consistent capture')
            canonical=max(normalized,key=lambda r:sum(number(v) is not None for v in r.values()))
            value=canonical.get('daily buy avg qty')
        elif prefer_capture:value=None
    try:qty=float(str(value).replace(',',''))
    except (TypeError,ValueError):raise ValueError('Captured daily buy avg qty is unavailable for this stock')
    if not math.isfinite(qty) or qty<=0:raise ValueError('Captured daily buy avg qty must be positive')
    return qty

def create(root,data,report):
    if any(c.get('symbol')==data.get('symbol') and c.get('side')==data.get('side') and c.get('rules_version')==data.get('rules_version') for c in report.get('watchlist',[])):
        raise ValueError('Watchlist discovery has no confirmed entry; dashboard confirmation and entry safety are required')
    calls=[*(report.get('long_lifecycle') or []),*(report.get('short_lifecycle') or []),*(report.get('history') or [])]
    c=next((c for c in calls if c.get('symbol')==data.get('symbol') and c.get('side')==data.get('side') and c.get('rules_version')==data.get('rules_version') and c.get('session_date')==data.get('session_date')),None)
    if c is None:
        with snapshot_store.connect(Path(root)/"quanttrade_evidence.sqlite3",readonly=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='architecture_calls'").fetchone():
                for raw, in db.execute('SELECT payload FROM architecture_calls WHERE session=? AND side=? AND symbol=?',(data.get('session_date'),data.get('side'),data.get('symbol'))):
                    candidate=json.loads(raw)
                    if candidate.get('rules_version')==data.get('rules_version'):c=candidate;break
            if c is not None:
                pass
            elif db.execute("SELECT 1 FROM sqlite_master WHERE name='research_call_events'").fetchone():
                r=db.execute('SELECT payload_json FROM research_call_events WHERE session_date=? AND side=? AND symbol=? AND rules_version=?',(data.get('session_date'),data.get('side'),data.get('symbol'),data.get('rules_version'))).fetchone()
                if r:c=json.loads(r[0]);c['session_date']=data['session_date']
    if not c:raise ValueError('Selected radar call is unavailable')
    price=float(c['ltp']);snapshot=data.get('quantity_capture_time')
    qty=daily_quantity(root,c,snapshot,prefer_capture=bool(snapshot))
    if not math.isfinite(price) or price<=0:raise ValueError('Captured entry price is unavailable')
    identity=json.dumps([c['session_date'],c['rules_version'],c['side'],c['symbol']],separators=(',',':'))
    p=dict(id=identity,symbol=c['symbol'],side=c['side'],rules_version=c['rules_version'],config_hash=c.get('config_hash'),session_date=c['session_date'],traded_at=datetime.now(timezone.utc).isoformat(),entry_price=price,quantity=qty,ltp=price,source='Simulated trade',signal_key=json.dumps([c['session_date'],c['side'],c['symbol']],separators=(',',':')),stop=c.get('trailing_stop'),quantity_basis='Captured daily buy avg qty',quantity_capture_time=snapshot)
    with connect(root) as db:
        auto=db.execute('SELECT payload FROM paper_calls WHERE id=?',(identity,)).fetchone()
        if auto:return dict(json.loads(auto[0]),source='Auto paper call',duplicate_prevented=True)
        db.execute('INSERT OR IGNORE INTO positions VALUES(?,?)',(identity,json.dumps(p)))
        return json.loads(db.execute('SELECT payload FROM positions WHERE id=?',(identity,)).fetchone()[0])

def import_declared(root,p):
    """Migrate an existing browser declaration without inventing an execution."""
    parts=json.loads(p['id'])
    if len(parts)!=4 or parts[2] not in ('long','short'):raise ValueError('Invalid declaration identity')
    price=float(p['entry_price']);qty=float(p['quantity']);t=datetime.fromisoformat(p['traded_at'])
    if t.tzinfo is None:raise ValueError('Timezone required for declaration date')
    if not math.isfinite(price) or price<=0 or not math.isfinite(qty) or qty<1 or qty!=int(qty):raise ValueError('Invalid declaration price or size')
    p={k:p[k] for k in ['symbol','side','entry_price','quantity','traded_at','ltp','signal_key'] if k in p}
    p.update(id=json.dumps(parts,separators=(',',':')),session_date=parts[0],rules_version=parts[1],side=parts[2],symbol=parts[3],source='Migrated declared trade')
    with connect(root) as db:db.execute('INSERT OR IGNORE INTO positions VALUES(?,?)',(p['id'],json.dumps(p)))
    return p

def sync(root):
    evidence=snapshot_store.connect(Path(root)/"quanttrade_evidence.sqlite3",readonly=True)
    has_arch=evidence.execute("SELECT 1 FROM sqlite_master WHERE name='architecture_calls'").fetchone()
    results=[]
    with connect(root) as db:
        for identity,raw in db.execute('SELECT id,payload FROM positions').fetchall():
            p=json.loads(raw);c=None
            if has_arch:
                rows=evidence.execute('SELECT payload FROM architecture_calls WHERE session=? AND side=? AND symbol=?',(p['session_date'],p['side'],p['symbol'])).fetchall()
                c=next((json.loads(r[0]) for r in rows if json.loads(r[0]).get('rules_version')==p['rules_version'] and (not p.get('config_hash') or json.loads(r[0]).get('config_hash')==p['config_hash'])),None)
            if c:
                if not p.get('quote_time') or c.get('last_observed_capture','')>=p['quote_time']:
                    p.update(ltp=c.get('ltp'),quote_time=c.get('last_observed_capture'))
                p.update(stop=c.get('trailing_stop'),signal=c.get('lifecycle_status'),quote_stale=c.get('quote_stale'))
                p.setdefault('call_entry_price',c.get('entry_ltp'))
                from research_policy import number
                p['session_change_pct']=number(c.get('technical',{}).get('% change',c.get('percent_change')))
                if not p.get('exit_price') and c.get('return_frozen') and datetime.fromisoformat(c['exit_signal_time'])>=datetime.fromisoformat(p['traded_at']):
                    price=float(c['exit_signal_ltp']);gain=(price-p['entry_price'])*(1 if p['side']=='long' else -1);p.update(exit_price=price,exit_time=c['exit_signal_time'],overall_pnl=gain*p['quantity'],return_frozen=True,return_pct=gain/p['entry_price']*100)
                    db.execute('INSERT OR IGNORE INTO exits VALUES(?,?,?,?,?)',(identity,p['exit_time'],price,p['overall_pnl'],json.dumps(p)))
            frozen=db.execute('SELECT payload FROM exits WHERE position_id=?',(identity,)).fetchone()
            if frozen:
                saved=json.loads(frozen[0]);p.update({k:saved[k] for k in ['exit_price','exit_time','overall_pnl','return_frozen','return_pct']})
            # Quote marking is independent of call admission; never invent a
            # tick when a symbol has disappeared or widget prices conflict.
            has_rows=evidence.execute("SELECT 1 FROM sqlite_master WHERE name='dashboard_row_history'").fetchone()
            if has_rows:
                latest=evidence.execute('SELECT MAX(captured_at_utc) FROM dashboard_row_history WHERE symbol=? AND captured_at_utc>=? AND captured_at_utc<?',(p['symbol'],p['session_date']+'T03:45:00',p['session_date']+'T10:00:01')).fetchone()[0]
                if latest and (not p.get('quote_time') or latest>p['quote_time']):
                    from research_policy import number
                    rows=evidence.execute('SELECT columns_json FROM dashboard_row_history WHERE symbol=? AND captured_at_utc=?',(p['symbol'],latest)).fetchall()
                    quotes={number(next((v for k,v in json.loads(r[0]).items() if k.lower()=='ltp'),None)) for r in rows}-{None}
                    if len(quotes)==1 and next(iter(quotes))>0:
                        changes={number(next((v for k,v in json.loads(r[0]).items() if k.lower()=='% change'),None)) for r in rows}-{None}
                        p.update(ltp=next(iter(quotes)),quote_time=latest,session_change_pct=next(iter(changes)) if len(changes)==1 else None)
            sign=1 if p['side']=='long' else -1
            if p.get('ltp') is not None:
                effective=p.get('exit_price') if p.get('return_frozen') else p['ltp']
                p['return_pct']=sign*(effective/p['entry_price']-1)*100
                if p.get('call_entry_price'):
                    p['since_call_pct']=sign*(effective/p['call_entry_price']-1)*100
                if p.get('return_frozen'):p['post_exit_pct']=sign*(p['ltp']/p['exit_price']-1)*100
                else:p['unrealized_pnl']=sign*(p['ltp']-p['entry_price'])*p['quantity']
            if p.get('quote_time'):
                age=(datetime.now(timezone.utc)-datetime.fromisoformat(p['quote_time'])).total_seconds()
                p['quote_stale']=age<0 or age>180
            db.execute('UPDATE positions SET payload=? WHERE id=?',(json.dumps(p),identity));results.append(p)
    evidence.close();return results

FALLBACK_QUANTITY=100

def value_position(p,sign):
    """Entry notional = qty x entry; P/L = qty x direction-adjusted (valuation - entry); return % = P/L / notional.
    Valuation = frozen simulated exit for exited positions, else the latest usable captured LTP (flagged if stale)."""
    qty,entry=p.get('quantity'),p.get('entry_price')
    p['entry_notional']=qty*entry if qty and entry else None
    if p.get('return_frozen'):
        p.update(valuation_price=p.get('exit_price'),valuation_time=p.get('exit_time'),valuation_basis='FROZEN SIMULATED EXIT')
    else:
        p.update(valuation_price=p.get('ltp'),valuation_time=p.get('quote_time'),valuation_basis='STALE LAST-KNOWN LTP' if p.get('quote_stale') else 'LATEST CAPTURED LTP')
    v=p.get('valuation_price')
    p['sim_pnl']=sign*(v-entry)*qty if v is not None and qty and entry else None
    p['return_pct']=p['sim_pnl']/p['entry_notional']*100 if p['sim_pnl'] is not None and p['entry_notional'] else None
    return p

def engine_revision():
    import hashlib
    h=hashlib.sha256()
    for name in ('alert_first_strategy.py','architecture_strategy.py','position_store.py'):
        f=Path(__file__).with_name(name)
        if f.exists():h.update(f.read_bytes())
    return h.hexdigest()[:12]

def strategy_summaries(records,session):
    """One ledger per ruleset. Overall Day P/L % = 100 x (booked + open P/L) / D, D = sum of entry notionals
    of every position opened today in that ruleset (open + exited). Never averages position percentages."""
    groups={}
    for p in records:
        if p.get('session_date')!=session or not p.get('entry_notional'):continue
        groups.setdefault(p.get('rules_version'),[]).append(p)
    out=[]
    for version,ps in sorted(groups.items()):
        D=sum(p['entry_notional'] for p in ps)
        booked=[p for p in ps if p.get('return_frozen')];opened=[p for p in ps if not p.get('return_frozen')]
        pending=[p for p in opened if p.get('paper_state')=='EXIT PENDING QUOTE']
        missing=[p for p in ps if p.get('sim_pnl') is None];stale=[p for p in opened if p.get('quote_stale')]
        bp=sum(p['sim_pnl'] for p in booked if p.get('sim_pnl') is not None);op=sum(p['sim_pnl'] for p in opened if p.get('sim_pnl') is not None)
        fresh=len(ps)-len(missing)-len(stale)
        pct=lambda x:round(100*x/D,4) if D else None
        times=sorted(p.get('entry_time') or '' for p in ps)
        deployed=sum(p['entry_notional'] for p in opened)
        vt=[p.get('valuation_time') for p in ps if p.get('valuation_time') and not p.get('quote_stale')]
        st=[p.get('valuation_time') for p in opened if p.get('quote_stale') and p.get('valuation_time')]
        out.append(dict(rules_version=version,shadow='SHADOW' in str(version),session=session,denominator='Return on total entry notional',
            total_entry_value=round(D,2),deployed_value=round(deployed,2),latest_valuation_time=max(vt) if vt else None,oldest_stale_valuation_time=min(st) if st else None,
            account_equity_return='UNAVAILABLE — no starting simulation capital configured',exit_alert_exits=sum(1 for p in booked if p.get('exit_alert')),
            total_entry_notional=round(D,2),overall_day_pct=pct(bp+op),booked_contribution_pct=pct(bp),open_contribution_pct=pct(op),
            booked_pnl=round(bp,2),open_pnl=round(op,2),calls=len(ps),open=len(opened)-len(pending),exited=len(booked),pending=len(pending),
            ambiguous=sum(1 for p in booked if p.get('ambiguous')),closed_positive_rate=round(100*sum(1 for p in booked if (p.get('sim_pnl') or 0)>0)/len(booked),1) if booked else None,
            unresolved=len(opened),stale_valuations=len(stale),missing_valuations=len(missing),
            coverage_pct=round(100*fresh/len(ps),1),status='INCOMPLETE' if stale or missing else 'COMPLETE',
            first_entry=times[0] or None,last_entry=times[-1] or None,costs='NOT MODELLED (gross only)',
            config_hash=next((p.get('config_hash') for p in ps if p.get('config_hash')),None),engine_revision=engine_revision(),
            quantity_convention='Frozen at entry: captured daily buy avg qty, else 100',valuation='Exited: frozen simulated exit; open: latest captured LTP (stale flagged)'))
    return out

def save_summaries(root,records):
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _Z
    session=_dt.now(_Z('Asia/Kolkata')).date().isoformat()
    rows=strategy_summaries(records,session)
    with connect(root) as db:
        db.execute('CREATE TABLE IF NOT EXISTS daily_strategy_summary(session TEXT,rules_version TEXT,updated_at TEXT,payload TEXT NOT NULL,PRIMARY KEY(session,rules_version))')
        now=_dt.now(_Z('UTC')).isoformat(timespec='seconds')
        for r in rows:db.execute('INSERT OR REPLACE INTO daily_strategy_summary VALUES(?,?,?,?)',(session,r['rules_version'],now,json.dumps(r)))
    out=Path(root)/'output'/f'eod_{session}';out.mkdir(parents=True,exist_ok=True)
    detail=[{k:p.get(k) for k in ('id','symbol','side','rules_version','entry_time','entry_price','quantity','quantity_basis','entry_notional','valuation_price','valuation_time','valuation_basis','sim_pnl','return_pct','return_frozen','exit_reason','exit_time','post_exit_pct','paper_state','ambiguous','quote_stale')} for p in records if p.get('session_date')==session]
    tmp=out/'simulation_summary.json.tmp';tmp.write_text(json.dumps(dict(session=session,strategies=rows,positions=detail),indent=1,default=str));tmp.replace(out/'simulation_summary.json')
    return rows

def entry_quantity(c):
    """Frozen simulation quantity: captured daily buy avg qty at entry if finite and positive, else 100."""
    row=c.get('entry_technical') or c.get('technical') or {}
    try:
        v=float(str(row.get('daily buy avg qty')).replace(',',''))
        if math.isfinite(v) and v>0:return v,'CAPTURED DAILY BUY AVERAGE (average buyer-initiated trade size; fractional = simulation reference, not a fill)'
    except (TypeError,ValueError):pass
    return float(FALLBACK_QUANTITY),'FALLBACK 100 (captured daily buy avg qty missing at entry)'

def simulations(root):
    """All recorded radar calls, independently of the Trade button."""
    evidence=snapshot_store.connect(Path(root)/"quanttrade_evidence.sqlite3",readonly=True)
    records=[]
    if evidence.execute("SELECT 1 FROM sqlite_master WHERE name='architecture_calls'").fetchone():
        records.extend(json.loads(r[0]) for r in evidence.execute('SELECT payload FROM architecture_calls'))
    if evidence.execute("SELECT 1 FROM sqlite_master WHERE name='research_call_events'").fetchone():
        for day,side,symbol,version,raw,latest,exit_time,exit_price in evidence.execute('SELECT c.session_date,c.side,c.symbol,c.rules_version,c.payload_json,l.last_payload_json,e.observed_at,e.ltp FROM research_call_events c LEFT JOIN opportunity_ledger l ON l.session_date=c.session_date AND l.side=c.side AND l.symbol=c.symbol LEFT JOIN research_exit_events e ON e.session_date=c.session_date AND e.side=c.side AND e.symbol=c.symbol'):
            c=json.loads(raw);current=json.loads(latest or '{}');c.update(session_date=day,side=side,symbol=symbol,rules_version=version,ltp=current.get('ltp'),return_frozen=exit_price is not None,exit_signal_time=exit_time,exit_signal_ltp=exit_price);records.append(c)
    output=[]
    with connect(root) as db:
        for c in records:
            identity=json.dumps([c['session_date'],c['rules_version'],c['side'],c['symbol']],separators=(',',':'))
            old=db.execute('SELECT payload FROM paper_calls WHERE id=?',(identity,)).fetchone();p=json.loads(old[0]) if old else {'id':identity,'symbol':c['symbol'],'side':c['side'],'session_date':c['session_date'],'rules_version':c['rules_version'],'quantity':None}
            try:entry=float(c.get('entry_ltp'))
            except (TypeError,ValueError):continue
            if not math.isfinite(entry) or entry<=0:continue  # never a position without a recorded qualification price
            try:q=float(c.get('ltp'));q=q if math.isfinite(q) and q>0 else None
            except (TypeError,ValueError):q=None
            p.setdefault('entry_price',entry);p.setdefault('entry_time',c.get('entry_time'))
            stale=bool(c.get('quote_stale')) or q is None
            p.update(ltp=q if q is not None else p.get('ltp'),quote_stale=stale,quote_time=c.get('last_observed_capture'),
                     initial_stop=c.get('initial_stop'),trailing_stop=c.get('trailing_stop'),target1=c.get('target1'),target2=c.get('target2'),
                     lifecycle_status=c.get('lifecycle_status'),families=c.get('families',[]))
            if not p.get('quantity_frozen'):
                qty,basis=entry_quantity(c);p.update(quantity=qty,quantity_basis=basis,quantity_frozen=True)
                if p.get('return_frozen') and p.get('booked_per_share') is not None:p['booked_pnl']=p['booked_per_share']*qty
            sign=1 if c['side']=='long' else -1
            if not p.get('return_frozen') and c.get('return_frozen'):
                exit_price=float(c['exit_signal_ltp']);gain=sign*(exit_price-p['entry_price'])
                status=str(c.get('lifecycle_status') or '')
                p.update(status='EXITED',return_frozen=True,exit_price=exit_price,exit_time=c.get('exit_signal_time'),exit_reason=status.replace('EXITED — ','') or 'EXIT',
                         exit_basis=c.get('return_basis'),ambiguous=bool(c.get('ambiguous_same_snapshot')),
                         booked_pct=gain/p['entry_price']*100,booked_per_share=gain,booked_pnl=gain*p['quantity'] if p['quantity'] is not None else None)
            if p.get('return_frozen'):
                p['post_exit_pct']=sign*(q/p['exit_price']-1)*100 if q is not None and not stale else None  # only from a fresh quote
                p['paper_state']='EXITED'
            else:
                if q is not None:p['since_call_pct']=sign*(q/p['entry_price']-1)*100
                p['open_pnl']=sign*(q-p['entry_price'])*p['quantity'] if q is not None and p['quantity'] is not None else None
                pending='EXIT PENDING' in str(c.get('lifecycle_status') or '')
                p['paper_state']='EXIT PENDING QUOTE' if pending else 'PRICE STALE' if stale else 'OPEN'
            if c.get('exit_alert'):p['exit_alert']=c['exit_alert']
            p['exit_pending_reason']=c.get('exit_pending_reason');p['exit_pending_since']=c.get('exit_pending_since')
            value_position(p,sign)
            p.pop('lakh_qty',None);p.pop('pnl_1l',None);p['shadow']='SHADOW' in str(p.get('rules_version'))
            db.execute('INSERT OR REPLACE INTO paper_calls VALUES(?,?)',(identity,json.dumps(p)));output.append(p)
    evidence.close()
    try:save_summaries(root,output)
    except Exception as error:print('summary save skipped:',error)
    return output
