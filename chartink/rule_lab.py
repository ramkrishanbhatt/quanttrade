"""Independent, versioned snapshot experiments. Never submits orders."""
import snapshot_store
import hashlib
import json
import math
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from research_policy import session_valid

ROOT = Path(__file__).resolve().parent
IST = ZoneInfo('Asia/Kolkata')

def numeric(value):
    try:
        n = float(str(value).replace(',', '').replace('₹', ''))
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None

def evaluate(node, row):
    """Three-valued AND/OR; missing is unknown, never a passing comparison."""
    if 'all' in node or 'any' in node:
        key = 'all' if 'all' in node else 'any'
        values = [evaluate(n, row) for n in node[key]]
        if key == 'all':
            return False if False in values else (None if None in values else True)
        return True if True in values else (None if None in values else False)
    a = numeric(row.get(node['field']))
    b = numeric(row.get(node['other'])) if 'other' in node else numeric(node['value'])
    if a is None or b is None:
        return None
    return {'>': a > b, '>=': a >= b, '<': a < b, '<=': a <= b}[node['op']]

def prepare(rows):
    grouped = {}
    for family, symbol, columns in rows:
        grouped.setdefault(symbol, []).append((family, {k.lower(): v for k,v in json.loads(columns).items()}))
    result = {}
    for symbol, entries in grouped.items():
        # No cross-widget feature stitching; choose one complete row, reject quote conflicts.
        row = max((r for _,r in entries), key=lambda r: sum(numeric(v) is not None for v in r.values())).copy()
        quotes = {numeric(r.get('ltp')) for _,r in entries}
        row['_quote_conflict'] = len(quotes - {None}) > 1
        row['_families'] = sorted({f for f,_ in entries})
        price, volume = numeric(row.get('ltp')), numeric(row.get('daily volume'))
        row['turnover_proxy'] = price * volume if price and volume is not None else None
        result[symbol] = row
    return result

def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS lab_config(hash TEXT PRIMARY KEY, config_json TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS lab_batches(snapshot_id INTEGER, hash TEXT, PRIMARY KEY(snapshot_id,hash));
    CREATE TABLE IF NOT EXISTS lab_evaluations(snapshot_id INTEGER,hash TEXT,symbol TEXT,decision TEXT,reason TEXT,PRIMARY KEY(snapshot_id,hash,symbol));
    CREATE TABLE IF NOT EXISTS lab_trials(session TEXT,hash TEXT,symbol TEXT,payload TEXT,PRIMARY KEY(session,hash,symbol));
    CREATE TABLE IF NOT EXISTS lab_events(session TEXT,hash TEXT,symbol TEXT,snapshot_id INTEGER,kind TEXT,payload TEXT,PRIMARY KEY(session,hash,symbol,snapshot_id,kind));
    ''')

def process(db, snapshot, configs, rows, now=None):
    sid, observed, bucket = snapshot
    valid = session_valid(observed, bucket or '', now)
    session = datetime.fromisoformat(observed).astimezone(IST).date().isoformat()
    for config in configs:
        raw = json.dumps(config, sort_keys=True)
        key = hashlib.sha256(raw.encode()).hexdigest()[:16]
        db.execute('INSERT OR IGNORE INTO lab_config VALUES (?,?)', (key,raw))
        if not valid or db.execute('SELECT 1 FROM lab_batches WHERE snapshot_id=? AND hash=?',(sid,key)).fetchone():
            continue
        direction = 1 if config['side']=='long' else -1
        existing = {s:json.loads(p) for s,p in db.execute('SELECT symbol,payload FROM lab_trials WHERE session=? AND hash=?',(session,key))}
        for symbol in sorted(set(rows)|set(existing)):
            row = rows.get(symbol, {})
            p = numeric(row.get('ltp'))
            usable = p is not None and p>0 and not row.get('_quote_conflict', False)
            stop = numeric(row.get(config['stop_field']))
            risk = direction*(p-stop)/p*100 if usable and stop is not None else None
            local_capture = datetime.fromisoformat(observed).astimezone(IST)
            row = dict(row, risk_pct=risk,
                       entry_minutes_ist=local_capture.hour*60+local_capture.minute)
            passed = evaluate(config['entry'],row) if usable else None
            reason = 'quote missing/conflicting' if not usable else ('required input unavailable' if passed is None else 'JSON condition result')
            db.execute('INSERT INTO lab_evaluations VALUES (?,?,?,?,?)',(sid,key,symbol,'PASS' if passed else ('UNKNOWN' if passed is None else 'FAIL'),reason))
            trial = existing.get(symbol)
            if trial is None:
                if passed is not True:
                    continue
                trial = dict(symbol=symbol, side=config['side'], entry=p, entry_low=p, entry_high=p,
                             call_time=observed, last_time=observed, ltp=p, stop=stop, initial_stop=stop,
                             mfe=0.0, mae=0.0, since_call=0.0, state='OPEN', stale=False,
                             profit_protection_reached=False, families=row.get('_families',[]), gaps=0)
                db.execute('INSERT INTO lab_events VALUES (?,?,?,?,?,?)',(session,key,symbol,sid,'ENTRY',json.dumps(trial)))
            elif trial['state']=='OPEN':
                trial['stale'] = not usable
                if usable:
                    gap = (datetime.fromisoformat(observed)-datetime.fromisoformat(trial['last_time'])).total_seconds()
                    trial['gaps'] += int(gap>120)
                    gain = direction*(p/trial['entry']-1)*100
                    trial.update(ltp=p,last_time=observed,since_call=gain,mfe=max(trial['mfe'],gain),mae=min(trial['mae'],gain))
                    if gain>=1 and not trial['profit_protection_reached']:
                        trial['profit_protection_reached']=True
                        trial['first_one_pct_time']=observed
                    # A newly calculated stop cannot be hit retroactively in this snapshot.
                    hit = direction*(p-trial['stop'])<=0
                    local = datetime.fromisoformat(observed).astimezone(IST)
                    if hit or (local.hour==15 and local.minute>=30):
                        trial.update(state='TRAIL HIT' if hit else 'SESSION END', exit_price=p, exit_time=observed, result_pct=gain)
                        db.execute('INSERT INTO lab_events VALUES (?,?,?,?,?,?)',(session,key,symbol,sid,'EXIT',json.dumps(trial)))
                    else:
                        candidates=[trial['stop']]
                        if stop is not None and stop>0 and direction*(p-stop)>0:
                            candidates.append(stop)
                        if trial['profit_protection_reached']:
                            candidates.append(trial['entry'])
                        new_stop=max(candidates) if direction==1 else min(candidates)
                        if new_stop!=trial['stop']:
                            trial['stop']=new_stop
                            db.execute('INSERT INTO lab_events VALUES (?,?,?,?,?,?)',(session,key,symbol,sid,'TRAIL',json.dumps({'stop':new_stop,'time':observed})))
            db.execute('INSERT OR REPLACE INTO lab_trials VALUES (?,?,?,?)',(session,key,symbol,json.dumps(trial)))
        db.execute('INSERT INTO lab_batches VALUES (?,?)',(sid,key))
    return valid, session

def run(database=None, output=None, now=None):
    configs=[json.loads(p.read_text()) for p in sorted((ROOT/'rule_lab').glob('rules*.json'))]
    configs=[c for c in configs if c.get('enabled',True)]
    with snapshot_store.connect(database or ROOT/'quanttrade_evidence.sqlite3') as db:
        setup(db)
        snap=db.execute("SELECT id,captured_at_utc,completed_bucket_text FROM browser_snapshots WHERE source='chartink_dashboard' ORDER BY id DESC LIMIT 1").fetchone()
        if not snap:
            return
        rows=prepare(db.execute('SELECT scanner_family,symbol,columns_json FROM dashboard_row_history WHERE captured_at_utc=? AND snapshot_id=?',(snap[1],snap[0])))
        valid,session=process(db,snap,configs,rows,now)
        strategies=[]
        for c in configs:
            key=hashlib.sha256(json.dumps(c,sort_keys=True).encode()).hexdigest()[:16]
            trials=[json.loads(r[0]) for r in db.execute('SELECT payload FROM lab_trials WHERE session=? AND hash=?',(session,key))]
            closed=[t for t in trials if t['state']!='OPEN']
            wins=sum(t['result_pct']>0 for t in closed)
            losses=sum(t['result_pct']<0 for t in closed)
            strategies.append(dict(config=c,hash=key,trials=trials,calls=len(trials),closed=len(closed),wins=wins,losses=losses,
                                   flats=len(closed)-wins-losses,win_rate=100*wins/len(closed) if closed else None,
                                   mean_closed_pct=sum(t['result_pct'] for t in closed)/len(closed) if closed else None,
                                   protected=sum(t['profit_protection_reached'] for t in trials)))
    report=dict(session=session,captured_at=snap[1],source_fresh=valid,strategies=strategies,
                note='Forward-only snapshot research. Observed-price exits, before costs; not fills or validated win probabilities. Missing intervals can hide stop crossings. No automatic promotion.')
    target=Path(output or ROOT/'rule_lab_report.json')
    temp=target.with_suffix('.tmp')
    temp.write_text(json.dumps(report,indent=2))
    temp.replace(target)
    return report

if __name__=='__main__':
    run()
